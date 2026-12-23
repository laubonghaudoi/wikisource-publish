"""Prepare, publish and verify a page-by-page edition of a book already in the main namespace."""
from __future__ import annotations

import calendar
from contextlib import contextmanager
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import unquote

from md_wikitext import Node, _parse, canonical_text, list_signatures, load_markdown, table_signatures
from privacy_guard import check_outbound_text
from publisher.models import CREDENTIALS, PublicationError, clients, digest, json_write, now
from publisher.page_site import (EMBEDDED, SplitFile, crop, embed, index_text, labels, layout, level_of, page_text, pagelist, parse_page,
                                 rebuild_main, same_page, scan_page, section_of, simulate, simulate_raw, transcluded)
from publisher.page_split import PageSplitError, finish, partition, reorder, split_book
from publisher.validation import document_structure

PAGE_SUMMARY = "據掃描件逐頁錄入本站既有錄文（AI 輔助轉錄，未經人手校對）"
BLANK_SUMMARY = "空白頁"
FIX_SUMMARY = "對照掃描更正錄文（AI 輔助，未經人手校對）"
INDEX_SUMMARY = "建立索引頁"
MAIN_SUMMARY = "改為嵌入 Page: 掃描頁，取代原直接錄入正文（同一底本）"
SLOW, FAST = 62, 6
ADDED = "加圖:"
JOB, JOURNAL = "pages-job.json", "pages-journal.jsonl"
STAMPS = Path.home() / ".cache/wikisource-publish"
HANDOVER = 1.0
_NUMBER = re.compile(r'<span[^>]*><span class="pagenum.*?</span></span></span>', re.S)


def _login(path=None):
    commons, wiki = clients(path or CREDENTIALS)
    commons.login()
    wiki.login()
    return commons, wiki


def _identity(wiki) -> tuple[str, bool]:
    info = wiki.request({"action": "query", "meta": "userinfo", "uiprop": "groups|rights"})["query"]["userinfo"]
    return info["name"], "bot" in info.get("groups", []) and "bot" in info.get("rights", [])


@contextmanager
def paced(account: str, gap: float):
    """Hold a machine-wide lock per account so runs, stages and parallel jobs share one interval."""
    STAMPS.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(account.encode("utf-8")).hexdigest()[:16]
    with (STAMPS / f"write-{name}").open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        try:
            last = float(stream.read().strip() or 0)
        except ValueError:
            last = time.time()
        wait = last + gap - time.time()
        if wait > 0:
            time.sleep(min(wait, gap))

        def stamp():
            stream.seek(0)
            stream.truncate()
            stream.write(str(time.time()))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            yield stamp
        finally:
            stamp()
            # Without a pause the same process takes the lock back before a waiting one wakes up.
            fcntl.flock(stream, fcntl.LOCK_UN)
            if HANDOVER:
                time.sleep(HANDOVER)


def wait_for_account(wiki, account: str, gap: float, tries: int = 3) -> None:
    """Count edits made by other programs or by hand on the same account; stop if one is still running."""
    for _ in range(tries):
        rows = wiki.request({"action": "query", "list": "usercontribs", "ucuser": account, "uclimit": 1,
                             "ucprop": "timestamp"})["query"]["usercontribs"]
        if not rows:
            return
        wait = calendar.timegm(time.strptime(rows[0]["timestamp"], "%Y-%m-%dT%H:%M:%SZ")) + gap - time.time()
        if wait <= 0:
            return
        time.sleep(min(wait, gap))
    raise PublicationError("同一帳號有另一個程式寫緊，停低免得太密。")


def _library(root: Path, record: str) -> Path:
    sys.path.insert(0, str(root / "工具"))
    try:
        from 共用 import record_dir
    finally:
        sys.path.pop(0)
    return Path(record_dir(record))


def _main_text(folder: Path, record: dict) -> Path:
    texts = record.get("texts") or []
    chosen = [t for t in texts if t.get("primary")] or (texts if len(texts) == 1 else [])
    if len(chosen) != 1:
        raise PublicationError("館藏記錄冇唯一主稿。")
    return folder / chosen[0]["file"]


def _seal(job: dict) -> str:
    body = {k: v for k, v in job.items() if k != "seal"}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def load_job(work: Path) -> dict:
    """Load a job only if the reviewed files and the data to be written are still the same thing."""
    job = json.loads((work / JOB).read_text(encoding="utf-8"))
    if job.get("seal") != _seal(job):
        raise PublicationError("工作檔準備好之後改過。請重新 prepare。")
    wanted = {x["file"] for x in _indexes(job)} | {f"pages/{n:04d}.wiki" for n in job["sources"]}
    wanted |= {main[k] for main in job["mains"] for k in ("file", "whole", "previous")}
    if set(job["files"]) != wanted:
        raise PublicationError("工作檔清單唔齊。請重新 prepare。")
    for name, sha in job["files"].items():
        if digest(work / name) != sha:
            raise PublicationError(f"準備好之後檔案有變：{name}。請重新 prepare。")
    for page, n in zip(job["pages"], job["sources"]):
        if (work / f"pages/{n:04d}.wiki").read_text(encoding="utf-8") != page_text(page, "帳號"):
            raise PublicationError(f"第 {n} 張審閱稿同寫入稿唔同。")
    if job.get("parts"):
        job["filename"] = SplitFile(job["parts"])
    return job


def _indexes(job: dict) -> list[dict]:
    return job.get("indexes") or [dict(title="Index:" + job["filename"], file="index.wiki", revision=job.get("index_revision"), begin=0)]


def existing_pages(wiki, filename: str, numbers) -> dict[int, dict]:
    """Read current Page: entries in batches; missing pages are omitted."""
    out, numbers = {}, list(numbers)
    where = {scan_page(filename, n).replace("_", " "): n for n in numbers}
    for i in range(0, len(numbers), 40):
        data = wiki.request({"action": "query", "prop": "revisions", "rvprop": "ids|content|user", "rvslots": "main",
                             "titles": "|".join(scan_page(filename, n) for n in numbers[i:i + 40])}, post=True)
        for entry in wiki._pages(data):
            if "missing" in entry:
                continue
            rev = entry["revisions"][0]
            slot = rev["slots"]["main"]
            out[where[entry["title"]]] = dict(revid=rev["revid"], user=rev.get("user"),
                                                                content=slot.get("content", slot.get("*", "")))
    return out


def _journal(work: Path) -> list[dict]:
    path, rows = work / JOURNAL, []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            try:
                rows.append(json.loads(line))
            except ValueError:
                if i != len(lines) - 1:
                    raise PublicationError(f"寫入記錄第 {i + 1} 行壞咗，要人手核對。") from None
    return rows


def journal_rows(work: Path, state: str | None = None) -> dict[str, dict]:
    """Last journal row per title, optionally only rows in one state."""
    return {row["title"]: row for row in _journal(work) if state in (None, row["state"])}


def _write_journal(work: Path, **row) -> None:
    path = work / JOURNAL
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        path.write_text(text[: text.rfind("\n") + 1], encoding="utf-8")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(utc=now(), **row), ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def keep_versions(work: Path, filename: str, values) -> None:
    """Record that a person has read someone else's version of a page and wants it kept."""
    for value in values or []:
        match = re.fullmatch(r"(\d+):(\d+)", value)
        if not match:
            raise PublicationError("保留別人版本要寫「張:修訂號」。")
        _write_journal(work, title=scan_page(filename, int(match[1])), state="保留", revid=int(match[2]))


def adopt_versions(work: Path, filename: str, values) -> None:
    """Record that a person has read someone else's version of a page and wants our corrected text in its place."""
    for value in values or []:
        match = re.fullmatch(r"(\d+):(\d+)", value)
        if not match:
            raise PublicationError("接手別人版本要寫「張:修訂號」。")
        _write_journal(work, title=scan_page(filename, int(match[1])), state="接手", revid=int(match[2]))


def compare_existing(wiki, work: Path, filename: str, wanted: dict[int, str]) -> dict:
    """Sort live pages: same text, kept after review, ours to correct, in conflict, or gone since we wrote them."""
    present, done, kept = existing_pages(wiki, filename, wanted), journal_rows(work, "完成"), journal_rows(work, "保留")
    adopted = journal_rows(work, "接手")
    out = dict(present=present, improved=[], kept=[], update=[], conflict=[], deleted=[])
    for n, text in wanted.items():
        name, row = scan_page(filename, n), present.get(n)
        if row is None:
            if name in done:
                out["deleted"].append(n)
            continue
        if same_page(row["content"], text):
            continue
        try:
            stored = parse_page(row["content"])
        except PublicationError:
            stored = dict(level=0, body="")
        mine = parse_page(text)
        emptied = bool(mine["body"].strip()) and (stored["level"] == 0 or not stored["body"].strip())
        if stored["body"].rstrip() == mine["body"].rstrip() and not emptied:
            out["improved"].append(n)
        elif kept.get(name, {}).get("revid") == row["revid"] and not emptied:
            out["kept"].append(n)
        elif done.get(name, {}).get("revid") == row["revid"] or adopted.get(name, {}).get("revid") == row["revid"]:
            out["update"].append(n)
        else:
            out["conflict"].append(dict(張=n, 修訂=row["revid"], 帳號=row["user"], 清空=emptied,
                                        字數差=len(stored["body"].strip()) - len(mine["body"].strip())))
    return out


def _seen_file() -> Path:
    return STAMPS / "talk-seen.json"


def unread(wiki, titles, seen=()) -> list[str]:
    """Talk pages with a revision nobody has acknowledged. Acknowledgements are kept machine-wide."""
    path = _seen_file()
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    out, changed = [], False
    for title in titles:
        revid = wiki.page(title)["revid"]
        if revid is None or revid in known.get(title, []):
            continue
        if revid in set(seen or []):
            known.setdefault(title, []).append(revid)
            changed = True
        else:
            out.append(f"{title}（修訂 {revid}）")
    if changed:
        json_write(path, known)
    return out


def deleted_before(wiki, title: str) -> bool:
    data = wiki.request({"action": "query", "list": "logevents", "letype": "delete", "letitle": title, "lelimit": 1})
    return bool(data["query"]["logevents"])


_NOTE_LIST = re.compile(r'<ol class="references"[^>]*>(.*?)</ol>', re.S)


def _notes_apart(rendered: str) -> tuple[str, list[str]]:
    """Text without note numbers and lists, and the notes themselves; a note list may sit on a later page."""
    notes = [_plain(re.sub(r'<span class="mw-cite-backlink">.*?</span>(?=\s*<span class="reference-text)', "", x, flags=re.S))
             for part in _NOTE_LIST.findall(rendered) for x in re.findall(r"<li\b.*?</li>", part, re.S)]
    return _plain(re.sub(r'<sup\b[^>]*class="reference"[^>]*>.*?</sup>', "", _NOTE_LIST.sub("", rendered), flags=re.S)), sorted(notes)


def _plain(value: str) -> str:
    return re.sub(r"\s+|\u200b", "", canonical_text(value))


def _containers(rendered: str) -> list[str]:
    """HTML of each transcluded region, without page-number markers."""
    rendered = _NUMBER.sub("", rendered)
    out = []
    for match in re.finditer(r'<div class="prp-pages-output"[^>]*>', rendered):
        depth = 0
        for tag in re.finditer(r"<(/?)div\b[^>]*>", rendered[match.start():]):
            depth += -1 if tag[1] else 1
            if not depth:
                out.append(rendered[match.start():match.start() + tag.end()])
                break
    return out


def _titles(sections: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Entries of the table of contents beside the text."""
    return [(level, _plain(line)) for level, line in sections]


def paragraphs(rendered: str) -> list[str]:
    """Text of each block, in order, so that merged or split paragraphs show up as differences."""
    blocks = {"p", "li", "td", "th", "dd", "dt", "h1", "h2", "h3", "h4", "h5", "h6", "caption", "pre"}
    out: list[str] = []

    def go(node, held):
        inner = held
        if node.tag in blocks:
            inner = []
            out.append(inner)
        for child in node.children:
            if isinstance(child, str):
                if inner is not None:
                    inner.append(child)
                elif child.strip():
                    out.append([child])
            else:
                go(child, inner)

    go(_parse(rendered), None)
    return [t for t in (re.sub(r"[ \t\r\n\u200b]+", " ", "".join(x)).strip() for x in out) if t]


def leaks(rendered: str) -> list[str]:
    """Raw wiki markup visible to readers."""
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"(?s)<(style|script)\b.*?</\1>", "", rendered)))
    return [m[0][:40] for m in re.finditer(r"={2,6} |\{\||\|\}|\|-|\{\{|\}\}|\[\[|\]\]|</?noinclude", text)]


def _bare(rendered: str) -> list[str]:
    """Book text that lost its paragraph wrapper and would run at the wrong spacing."""
    out = []

    def go(node):
        for child in node.children:
            if isinstance(child, str) and child.strip() and node.tag == "div" and "prp-pages-output" in node.attrs.get("class", ""):
                out.append(child.strip()[:30])
            elif isinstance(child, Node):
                go(child)

    go(_parse(rendered))
    return out


def preview(wiki, job: dict, pages: list[dict], mains: list[dict], texts: list[str]) -> dict:
    """Write-free checks: each main page as readers would see it, then every page on its own."""
    results, shown, notes = [], "", []
    for main, whole in zip(mains, texts):
        part = pages[main["begin"]:main["end"]]
        shown_page = wiki.parse(simulate(part, job["filename"], job["sources"][main["begin"]:main["end"]], main["first"], main["last"]),
                                main["title"])
        expected_page = wiki.parse(whole, main["title"])
        joined, reference = _NUMBER.sub("", shown_page["html"]), expected_page["html"]
        a, b = _plain(joined), _plain(reference)
        body, listed = _notes_apart(joined)
        shown += body
        notes += listed
        left, right = paragraphs(joined), paragraphs(reference)
        row = dict(title=main["title"], text_equal=a == b, characters=len(b), paragraphs=len(right), paragraphs_equal=left == right,
                   tables_equal=table_signatures(joined) == table_signatures(reference), tables=len(table_signatures(reference)),
                   lists_equal=list_signatures(joined) == list_signatures(reference),
                   headings_equal=document_structure(joined)["headings"] == document_structure(reference)["headings"],
                   leaks=leaks(joined), bare=_bare(joined))
        if left != right:
            row["paragraph_example"] = next(((x, y) for x, y in zip(left, right) if x != y), (len(left), len(right)))
        row["contents"] = len(shown_page["sections"])
        row["contents_equal"] = _titles(shown_page["sections"]) == _titles(expected_page["sections"])
        row["ok"] = (all(row[k] for k in ("text_equal", "paragraphs_equal", "tables_equal", "lists_equal", "headings_equal", "contents_equal"))
                     and not any(row[k] for k in ("leaks", "bare")))
        results.append(row)
    alone, aside = [], []
    for i in range(0, len(pages), 25):
        for group, store in (([p for p in pages[i:i + 25] if p["body"] and not p.get("excluded")], alone),
                             ([p for p in pages[i:i + 25] if p.get("excluded")], aside)):
            text = "\n\n".join(f'<div id="pv{p["scan"]}">\n\n{p["header"]}{p["lead"]}{section_of(p["body"])}{p["tail"]}{p["footer"]}\n\n</div>'
                               for p in group)
            if text:
                store.append(wiki.parse(text, job["title"])["html"])
    page_leaks = [x for part in alone + aside for x in leaks(part)]
    body, listed = _notes_apart("".join(alone))
    single = body == shown and listed == sorted(notes)
    return dict(mains=results, page_leaks=page_leaks, single_equal=single, ok=single and not page_leaks and all(x["ok"] for x in results))


def _decided(rows: dict, key, action: str) -> bool:
    row = rows.get(str(key)) or {}
    return row.get("處理") == action and bool(str(row.get("理由") or "").strip())


def _crop_images(pages: list[dict], texts: list[str], choices: dict, mapping: dict, limit: int) -> list[str]:
    """Show only the photograph instead of the whole scan for facsimiles with a reviewed box."""
    for target, row in choices.items():
        if not row.get("裁"):
            continue
        source = mapping[target]
        pattern = re.compile(r"\[\[File:" + re.escape(source["filename"]) + r"\|page=" + str(source["page"]) + r"\|[^\[\]]*?\|alt=([^\[\]]*)\]\]")
        hits = 0
        for page in pages:
            def swap(match):
                boxes = row["裁"] if isinstance(row["裁"][0], list) else [row["裁"]]
                widths = row.get("闊", 380)
                widths = widths if isinstance(widths, list) else [widths] * len(boxes)
                rows = [crop(source["filename"], source["page"], box, row["圖"], html.unescape(match[1]), width, limit)
                        for box, width in zip(boxes, widths, strict=True)]
                # Wider crops scroll inside their own box on a phone instead of widening the page.
                return "\n\n".join(f'<div style="max-width:100%; overflow-x:auto;">\n{x}\n</div>' if width > 380 else x
                                   for x, width in zip(rows, widths))
            page["body"], n = pattern.subn(swap, page["body"])
            hits += n
        texts = [pattern.sub(swap, text) for text in texts]
        if hits != 1:
            raise PublicationError(f"要裁嘅圖喺逐頁稿出現 {hits} 次：{target}")
    return texts


def _spots(chunk: str, link: str):
    """Places on one page where a picture may go, best first."""
    yield f"\n\n{link}\n\n" + chunk.lstrip("\n")
    yield chunk.rstrip("\n") + f"\n\n{link}\n\n"
    if "\n\n" in chunk:
        head, _, last = chunk.rpartition("\n\n")
        yield f"{head}\n\n{link}\n\n{last}"


def _place_images(body: str, added: dict, build) -> dict:
    """Put each reviewed picture on its own page when the copy lacks it or keeps it elsewhere.

    ``build`` cuts the text into pages. A place is accepted only if the whole book, read without
    pictures, stays exactly the same: no sentence, list or table may be broken by the picture.
    """
    def reading(result):
        return (layout(result["wikitext"]),
                [(p["scan"], layout(p["body"]), p["header"], p["footer"]) for p in result["pages"]])

    result = build(body)
    if not added:
        return result
    plain = reading(result)
    for key, row in added.items():
        mark = f"<!-- scan {key} -->"
        if body.count(mark) != 1 or not str(row.get("說明") or "").strip() or re.search(r"[\[\]()|{}\n]", row["說明"]):
            raise PublicationError(f"加圖資料有誤：第 {key} 張。")
        start = body.index(mark) + len(mark)
        following = re.compile(r"<!-- scan \d+ -->").search(body, start)
        end = following.start() if following else len(body)
        for chunk in _spots(body[start:end], f"![{row['說明']}]({ADDED}{key})"):
            try:
                trial = body[:start] + chunk + body[end:]
                got = build(trial)
            except PageSplitError:
                continue
            if reading(got) == plain:
                body, result = trial, got
                break
        else:
            raise PublicationError(f"第 {key} 張放圖會斷開句子、列表或者表格，要人手定位置。")
    return result


def _parts(row: dict) -> list[dict]:
    """Published pages of the book in reading order, each with a section-safe name."""
    if len(row["頁"]) == 1:
        return [dict(title=row["頁"][0]["頁名"], name="全文", scan=1, inside=False, opening="")]
    out = []
    for item in row["頁"]:
        start = item.get("分頁起點")
        if not start:
            raise PublicationError(f"對照檔未記「{item['頁名']}」由邊張開始。")
        name = re.sub(r'[\s"<>|{}\[\]=]+', " ", item["頁名"].split("/", 1)[-1] if "/" in item["頁名"] else "卷首").strip()
        out.append(dict(title=item["頁名"], name=name, scan=start["張"], inside=start["頁中"], opening=start["開頭"]))
    # A root page that only describes the work and lists its parts stays as it is.
    if out[0]["title"] != row["文庫主頁"] and not row.get("主頁只列目錄"):
        raise PublicationError("對照檔第一頁唔係主頁。")
    if len({p["name"] for p in out}) != len(out) or out[0]["scan"] != 1:
        raise PublicationError("分頁名重複，或者唔係由第一張開始。")
    return out


_NOTHING = dict(robot_added=False, differences=[], corrections=[], facsimiles_removed=[], facsimiles_retired=[], foreign_images=[],
                images_added=[], taken_down=[], image_changes=[], tail_images=[], stale_notes=[], outdated=[])


def _name(row) -> str:
    """Key for approving one image: file, scan page and caption together."""
    return "|".join(str(x or "") for x in row[:3])


def _collect(rows: list[dict], key: str) -> list:
    return [x for row in rows for x in row[key]]


_NOTE = r"\[\^[^\]\s]+\]:[^\n]*"


def note_marks_last(body: str) -> str:
    """Move page marks inside a run of note definitions to their own line after the run.

    Notes printed at the end of a chapter are shown where they are cited, so a page that breaks
    between two of them has no text of its own on the main page.
    """
    cited = {m[1]: m.start() for m in reversed(list(re.finditer(r"\[\^([^\]\s]+)\](?!:)", body)))}

    def move(m):
        marks = re.findall(r"<!-- scan \d+ -->", m[0])
        notes = [x for x in re.sub(r"<!-- scan \d+ -->", "", m[0]).split("\n") if x.strip()]
        # The wiki numbers notes in the order they are cited, whatever number the book prints.
        notes.sort(key=lambda x: cited.get(re.match(r"\[\^([^\]\s]+)\]", x)[1], len(body)))
        return "\n".join(notes) + ("\n\n" + "".join(marks) if marks else "")
    return re.sub(rf"(?m)^{_NOTE}(?:\n+{_NOTE})*", move, body)


def prepare(args) -> dict:
    import yaml
    root, work = Path(args.library).resolve(), Path(args.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    folder = _library(root, args.record)
    record = yaml.safe_load((folder / "記錄.yaml").read_text(encoding="utf-8"))
    rows = (json.loads(x) for x in Path(args.mapping).read_text(encoding="utf-8").splitlines())
    row = next((r for r in rows if r["登錄號"] == args.record), None)
    if row is None or not row["頁"]:
        raise PublicationError("對照檔冇呢冊，要先還原圖片同張次對照。")
    order = row.get("閱讀次序")
    if order and order == sorted(order):
        order = None
    if order and len(row["頁"]) != 1:
        raise PublicationError("倒裝本唔可以再分頁。")
    joins = row.get("倒讀接頁", {})
    arrange = (lambda text: reorder(text, order, joins)) if order else (lambda text: text)
    # Joins found after publication are left out when rebuilding what was published.
    published = {k: v for k, v in joins.items() if k not in row.get("倒讀新接", [])}
    arrange_old = (lambda text: reorder(text, order, published)) if order else arrange
    decided = json.loads(Path(args.decisions).read_text(encoding="utf-8")) if args.decisions else {}
    unknown = set(decided) - {"書影", "加圖", "主頁附圖", "空白", "頁首", "頁碼表", "已核"}
    if unknown:
        raise PublicationError(f"決定檔有唔明嘅欄位：{sorted(unknown)}")
    accepted = {k for k, v in decided.get("已核", {}).items() if str(v or "").strip()}
    source = _main_text(folder, record)
    _, body = load_markdown(source)
    body = note_marks_last(body)
    title, filename = row["文庫主頁"], row["共享資源檔"]
    parts = _parts(row)
    mapping, facsimiles = {}, []
    for item in (x for part in row["頁"] for x in part["圖片"]):
        if not item.get("本機"):
            continue
        mapping[item["本機"]] = dict(filename=item["檔名"], page=item["張"]) if item.get("張") else item["檔名"]
        if item.get("張") and item["本機"] not in facsimiles:
            facsimiles.append(item["本機"])
    choices = decided.get("書影", {})
    undecided = [x for x in facsimiles if not (_decided(choices, x, "留") or _decided(choices, x, "刪"))]
    unknown = [x for x in choices if x not in mapping]
    if unknown or any(row.get("裁") and isinstance(mapping[x], str) for x, row in choices.items()):
        raise PublicationError(f"書影決定有對照檔冇嘅圖，或者想裁獨立上載嘅圖：{unknown[:3]}")
    # Whole-page facsimiles may also be separate uploads without a scan number.
    drop = [x for x in mapping if _decided(choices, x, "刪")]
    added = decided.get("加圖", {})
    remote_page = row.get("共享資源張次") or list(range(1, len(re.findall(r"<!-- scan \d+ -->", body)) + 1))
    if any(not str(n).isdigit() or not 1 <= int(n) <= len(remote_page) for n in added):
        raise PublicationError("加圖嘅張次超出原檔。")
    mapping |= {ADDED + n: dict(filename=filename, page=remote_page[int(n) - 1]) for n in added}
    choices = choices | {ADDED + n: x for n, x in added.items()}
    twice = [n for n in added if any(mapping[x] == mapping[ADDED + n] for x in facsimiles if x not in drop)]
    if twice:
        raise PublicationError(f"呢啲張又加圖又留書影，會重複：{twice}")
    result = _place_images(body, added, lambda text: split_book(arrange(text), mapping, drop_images=drop, order=order))
    pages = result["pages"]
    finish(pages)
    texts = partition(result, parts)
    if len(remote_page) != len(pages):
        raise PublicationError("共享資源張次同館稿張數唔同。")
    sources = [remote_page[p["scan"] - 1] for p in pages]
    if sorted(sources) != list(range(1, len(pages) + 1)):
        raise PublicationError("共享資源張次唔係一對一。")
    account_login = _login(args.credentials)
    commons, wiki = account_login
    filename = _scan_files(commons, row)
    remote = commons.file_info(str(filename))
    _check_files(commons, filename, row["共享資源SHA1"], len(pages))
    texts = _crop_images(pages, texts, choices, mapping, remote["width"])
    blank, excluded = decided.get("空白", {}), []
    empty = [p["scan"] for p in pages if not p["body"]]
    unchecked = [n for n in empty if not str((blank.get(str(n)) or {}).get("說明") or "").strip()]
    for n in empty:
        extra = (blank.get(str(n)) or {}).get("不嵌入文字")
        if extra:
            if re.search(r"noinclude|pagequality", extra):
                raise PublicationError(f"第 {n} 張嘅文字唔可以含頁面標記。")
            next(p for p in pages if p["scan"] == n).update(body=extra.strip(), excluded=True)
            excluded.append(remote_page[n - 1])
    earlier = [None] * len(parts)
    if args.previous_text:
        _, old_body = load_markdown(Path(args.previous_text))
        old_body = note_marks_last(old_body)
        earlier = partition(split_book(arrange_old(old_body), mapping, drop_images=[x for x in drop if x in old_body], order=order), parts)
    mains, rebuilt, used = [], [], set()
    captions, home = {}, {}
    marks = list(re.finditer(r"<!-- scan (\d+) -->", body))
    for k, mark in enumerate(marks):
        chunk = body[mark.end() : marks[k + 1].start() if k + 1 < len(marks) else len(body)]
        for caption, target in re.findall(r"!\[([^\]]*)\]\(<?([^)>]*)>?\)", chunk):
            captions[target], home[target] = caption, int(mark[1])
        for tag in re.findall(r"<img\b[^>]*>", chunk):
            field = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            captions[field.get("src")], home[field.get("src")] = html.unescape(field.get("alt", "")), int(mark[1])
    folio = next(iter(folder.glob("*-folio.json")), None)
    folio = json.loads(folio.read_text(encoding="utf-8")) if folio else None
    listed = decided.get("頁碼表") or pagelist(len(pages), folio, remote_page)
    if not re.fullmatch(r'<pagelist(?: \d+(?:to\d+)?=(?:\d+|"[^"\[\]{}().\'|<>]*"))* />', listed):
        raise PublicationError("頁碼表格式有誤。")
    if any(int(x) > len(pages) for m in re.finditer(r" (\d+)(?:to(\d+))?=", listed) for x in m.groups() if x):
        raise PublicationError("頁碼表有張次超出原檔。")
    names, blank = labels(listed, sources), {n for p, n in zip(pages, sources) if not level_of(p)}
    written = journal_rows(work, "完成")
    for i, part in enumerate(parts):
        begin = part["scan"] - 1
        end = len(pages) if i + 1 == len(parts) else parts[i + 1]["scan"] - (0 if parts[i + 1]["inside"] else 1)
        first = part["name"] if part["inside"] else ""
        last = part["name"] if i + 1 < len(parts) and parts[i + 1]["inside"] else ""
        if not first and f'<section begin="{part["name"]}" />' in pages[begin]["body"] and not last:
            first = part["name"]
        live = wiki.page(part["title"])
        here = {p["scan"] for p in pages[begin:end]}
        dropped = [(*((mapping[x]["filename"], mapping[x]["page"]) if isinstance(mapping[x], dict) else (mapping[x], None)), captions[x])
                   for x in drop if home.get(x) in here]
        edits = [x for x in decided.get("頁首", []) if x["原文"] in (live["content"] or "")]
        used |= {x["原文"] for x in edits}
        tag = embed(filename, sources[begin:end], excluded, first, last, names, blank)
        done = written.get(part["title"], {})
        finished = done.get("stage") == "main" and done.get("revid") == live["revid"]
        if finished:
            # Converted by an earlier run and untouched since: keep it, and only check that it shows the same pages.
            rebuilt.append(dict(_NOTHING, text=live["content"], outdated=[] if tag in live["content"] else [part["title"]]))
        else:
            rebuilt.append(dict(_NOTHING, **rebuild_main(live["content"], texts[i], filename, sources, title if i == 0 else "", edits,
                                                         excluded, earlier[i], tag, dropped)))
        mains.append(dict(title=part["title"], file=f"main-{i:02d}.wiki", whole=f"whole-{i:02d}.wiki", previous=f"previous-{i:02d}.wiki",
                          begin=begin, end=end, first=first, last=last, base_revision=live["revid"], finished=finished,
                          live=live["content"]))
    idle = [x["原文"][:30] for x in decided.get("頁首", []) if x["原文"] not in used]
    if idle:
        raise PublicationError(f"頁首要改嘅字句喺現版搵唔到：{idle}")
    author = record.get("author") or record.get("compiler") or record.get("editor") or []
    fields = dict(Title=f"[[{title}]]", Author="、".join(map(str, author)), Year=str(record.get("issued") or "")[:4],
                  Publisher=str(record.get("publisher") or ""), Address=str(record.get("publisher-place") or ""))
    index = index_text(fields, listed)
    wanted = {n: page_text(p, "帳號") for p, n in zip(pages, sources)}
    keep_versions(work, filename, args.keep)
    adopt_versions(work, filename, getattr(args, "adopt", None))
    state = compare_existing(wiki, work, filename, wanted)
    indexes, own_index, at = [], True, 0
    for k, (name, _, count) in enumerate(getattr(filename, "parts", None) or [(filename, "", len(pages))]):
        now_ = wiki.page("Index:" + name)
        own = "Index:" + name in journal_rows(work, "完成")
        own_index = own_index and (own or now_["missing"])
        indexes.append(dict(title="Index:" + name, file=f"index{'-' + str(k + 1) if k else ''}.wiki", exists=not now_["missing"],
                            revision=now_["revid"] if "索引頁" in accepted else None, begin=at))
        at += count
    account, _ = _identity(wiki)
    account = args.account or account
    watched = [f"User talk:{account}", *(f"Talk:{x['title']}" for x in mains), *(f"User talk:{x}" for x in args.watch or [])]
    waiting = unread(wiki, watched, args.talk_seen)
    manual = [dict(scan=p["scan"], reason=m) for p in pages for m in p["manual"]]
    job = dict(schema=2, record=args.record, title=title, filename=filename, commons_sha1=row["共享資源SHA1"], sources=sources,
               source_sha256=digest(source), prepared_utc=now(), account=account,
               mains=[{k: v for k, v in x.items() if k != "live"} for x in mains], watched=watched, unread=waiting, index_exists=any(x["exists"] for x in indexes),
               indexes=indexes, parts=[list(x) for x in getattr(filename, "parts", [])],
               existing=sorted(state["present"]), improved=state["improved"], kept=state["kept"], update=state["update"],
               conflict=state["conflict"], deleted=state["deleted"], corrections=_collect(rebuilt, "corrections"),
               previous_sha256=digest(args.previous_text) if args.previous_text else None,
               differences=[dict(頁名=m["title"], **x) for m, row in zip(mains, rebuilt) for x in row["differences"]],
               robot_added=[m["title"] for m, row in zip(mains, rebuilt) if row["robot_added"]],
               facsimiles_removed=_collect(rebuilt, "facsimiles_removed"), foreign_images=_collect(rebuilt, "foreign_images"),
               pictures_placed=sorted(map(int, added)),
               images_added=[x for x in _collect(rebuilt, "images_added") if x[:2] not in {(filename, remote_page[int(n) - 1]) for n in added}], image_changes=_collect(rebuilt, "image_changes"),
               taken_down=_collect(rebuilt, "taken_down"), tail_images=_collect(rebuilt, "tail_images"), outdated=_collect(rebuilt, "outdated"), stale_notes=_collect(rebuilt, "stale_notes"),
               facsimiles_retired=[x[1] for x in _collect(rebuilt, "facsimiles_retired")], images_undecided=undecided, images_dropped=drop, blank=empty, blank_unchecked=unchecked, excluded=excluded,
               level_one=result["level_one"], manual=manual, pages=pages)
    names = {x["file"]: index if not x["begin"] else index_text(fields, f"<pagelist 1={x['begin'] + 1} />") for x in indexes}
    for main, row, text in zip(mains, rebuilt, texts):
        names |= {main["file"]: row["text"], main["whole"]: text, main["previous"]: main["live"]}
    names |= {f"pages/{n:04d}.wiki": text for n, text in wanted.items()}
    for name, text in names.items():
        check_outbound_text(text, field=name, disallow_forge_urls=not name.startswith(("main-", "previous-")))
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    job["files"] = {name: digest(work / name) for name in names}
    job["preview"] = preview(wiki, job, pages, mains, texts)
    attached = decided.get("主頁附圖", {})
    blockers = [text for flag, text in (
        (undecided, "有書影未決定留定刪"),
        ([n for n in job["facsimiles_removed"] if not _decided(attached, n, "刪")], "主頁附圖要移走而未核准"),
        (waiting, "討論頁有未確認睇過嘅留言"),
        ([x for x in job["foreign_images"] if "捨棄圖片:" + _name(x) not in accepted], "會刪走唔係我方加嘅圖"),
        ([x for x in job["images_added"] if "補回圖:" + _name(x) not in accepted], "新稿有主頁現版冇嘅圖"),
        (job["tail_images"], "書末之後仲有本書嘅圖，會重複"),
        (job["outdated"], "已換嘅主頁同新稿嘅嵌入範圍唔同"),
        (job["image_changes"] and "主頁圖片" not in accepted, "圖片次序或者說明有變"),
        (unchecked, "有空白張未對圖"),
        (state["conflict"], "已有唔同嘅逐頁內容"), ([n for n in state["deleted"] if scan_page(filename, n) not in (args.recreate or [])], "寫過嘅逐頁頁面俾人刪咗"),
        (job["index_exists"] and not own_index and "索引頁" not in accepted, "索引頁已經存在"),
        (job["differences"], "主頁現版同上次館稿有出入"),
        (job["stale_notes"] and "頁首說明" not in accepted, "頁首說明仲提到已移走嘅原圖"),
        (job["level_one"] > 1 and "一級標題" not in accepted, "有多過一個一級標題"),
        ([m for m in manual if f"頁界:{m['scan']}" not in accepted], "有頁界要人手核對"),
        (not job["preview"]["ok"], "預覽未通過")) if flag]
    job["blockers"], job["status"] = blockers, "blocked" if blockers else "prepared"
    job["seal"] = _seal(job)
    json_write(work / JOB, job)
    return job


def _scan_files(commons, row: dict) -> str:
    """The scan's file name, or all its files in order when the book was uploaded in parts."""
    more = row.get("續檔") or []
    if not more:
        return row["共享資源檔"]
    return SplitFile([(x["共享資源檔"], x["共享資源SHA1"], int(commons.file_info(x["共享資源檔"]).get("pagecount") or 0)) for x in [row, *more]])


def _check_files(commons, filename: str, sha1: str, pages: int) -> None:
    parts = getattr(filename, "parts", None) or [(filename, sha1, pages)]
    if sum(x[2] for x in parts) != pages:
        raise PublicationError(f"原檔合共 {sum(x[2] for x in parts)} 張，館稿 {pages} 張，對唔上。")
    for name, digest_, count in parts:
        _check_source(commons.file_info(str(name)), digest_, count)


def _check_source(remote, sha1: str, pages: int) -> None:
    if remote is None or remote.get("sha1") != sha1:
        raise PublicationError("共享資源原檔同對照記錄唔同。")
    if remote.get("pagecount") != pages:
        raise PublicationError(f"原檔 {remote.get('pagecount')} 張，館稿 {pages} 張，對唔上。")


def publish(args) -> dict:
    """Write one stage. Existing pages are never overwritten; every write is read back."""
    work = Path(args.workdir).resolve()
    job = load_job(work)
    if job["blockers"]:
        raise PublicationError("仲有阻滯：" + "；".join(job["blockers"]))
    commons, wiki = _login(args.credentials)
    _check_files(commons, job["filename"], job["commons_sha1"], len(job["pages"]))
    user, bot = _identity(wiki)
    if user != job["account"]:
        raise PublicationError(f"準備時指定帳號「{job['account']}」，而家登入嘅係「{user}」。")
    floor = FAST if bot else SLOW
    gap = args.gap if args.gap and args.gap >= floor else floor
    keep_versions(work, job["filename"], args.keep)
    wanted = {n: page_text(p, user) for p, n in zip(job["pages"], job["sources"])}

    def guard():
        waiting = unread(wiki, job["watched"], args.talk_seen)
        if waiting:
            raise PublicationError("有新留言，停低等人睇：" + "、".join(waiting))
        _check_files(commons, job["filename"], job["commons_sha1"], len(job["pages"]))

    def survey() -> dict:
        state = compare_existing(wiki, work, job["filename"], wanted)
        if state["conflict"]:
            raise PublicationError(f"呢啲張有別人內容，睇過先用 --keep 張:修訂號 保留；清空咗嘅要先喺站上處理：{state['conflict'][:10]}")
        gone = [n for n in state["deleted"] if scan_page(job["filename"], n) not in (args.recreate or [])]
        if gone:
            raise PublicationError(f"呢啲張寫過但而家冇咗，唔會自動重建：{gone[:20]}")
        return state

    def write(title, text, summary, check=None, **options):
        with paced(user, gap) as stamp:
            wait_for_account(wiki, user, gap)
            guard()
            if check:
                check()
            if options.get("create_only") and title not in (args.recreate or []) and deleted_before(wiki, title):
                raise PublicationError(f"{title} 有刪除記錄，管理員同意先用 --recreate 重建。")
            _write_journal(work, title=title, state="準備寫", stage=args.stage)
            stamp()
            result = wiki.edit(title, text, summary, bot=bot, **options)
            _write_journal(work, title=title, state="完成", stage=args.stage, revid=result["revid"], status=result["status"])
        return result

    started, indexes = journal_rows(work), _indexes(job)
    for x in indexes:
        x["now"], x["text"] = wiki.page(x["title"]), (work / x["file"]).read_text(encoding="utf-8")
        if started.get(x["title"], {}).get("state") == "準備寫" and not x["now"]["missing"] and x["now"]["content"].rstrip() == x["text"].rstrip():
            _write_journal(work, title=x["title"], state="完成", stage="index", revid=x["now"]["revid"], status="recovered")
    if args.stage == "index":
        done = journal_rows(work, "完成")
        left = [x for x in indexes if x["title"] not in done or x["now"]["missing"] and x["title"] in (args.recreate or [])]
        if not left:
            raise PublicationError("索引頁已經寫過。")
        for x in left:
            if x.get("revision") and x["now"]["revid"] == x["revision"]:
                # An index someone else opened, read and approved in prepare: fill it in rather than leave it bare.
                result = write(x["title"], x["text"], INDEX_SUMMARY, base_revision=x["revision"])
            else:
                result = write(x["title"], x["text"], INDEX_SUMMARY, create_only=True, start_timestamp=job["prepared_utc"][:19] + "Z")
        return result
    for x in indexes:
        if x["now"]["missing"]:
            raise PublicationError("要先建立索引頁。")
        if x["title"] not in journal_rows(work, "完成") and x["now"]["revid"] != x.get("revision"):
            raise PublicationError("索引頁唔係我方建立，亦未核准。重新 prepare 睇過先繼續。")
    for n, row in existing_pages(wiki, job["filename"], wanted).items():
        name = scan_page(job["filename"], n)
        if started.get(name, {}).get("state") == "準備寫" and same_page(row["content"], wanted[n]):
            _write_journal(work, title=name, state="完成", stage="pages", revid=row["revid"], status="recovered")
    state = survey()
    if args.stage == "pages":
        todo = [n for n in job["sources"] if n not in state["present"] or n in state["update"]]
        for n in todo[: args.limit or None]:
            name = scan_page(job["filename"], n)
            if n in state["update"]:
                options, summary = dict(base_revision=state["present"][n]["revid"]), FIX_SUMMARY
            else:
                options = dict(create_only=True, start_timestamp=job["prepared_utc"][:19] + "Z")
                summary = BLANK_SUMMARY if parse_page(wanted[n])["level"] == 0 else PAGE_SUMMARY
            result = write(name, wanted[n], summary, **options)
            stored = existing_pages(wiki, job["filename"], [n]).get(n)
            if stored is None or not same_page(stored["content"], wanted[n]):
                raise PublicationError(f"第 {n} 張儲存後讀回唔一致。")
            print(n, result["revid"], flush=True)
        written = len(todo[: args.limit or None])
        return dict(written=written, left=len(todo) - written, gap=gap, improved=state["improved"], kept=state["kept"])

    def ready():
        state = survey()
        waiting = [n for n in wanted if n not in state["present"] or n in state["update"]]
        if waiting:
            raise PublicationError(f"仲有 {len(waiting)} 張未寫好，唔可以換主頁。")
        for main in job["mains"]:
            numbers = job["sources"][main["begin"]:main["end"]]
            for n, first, last in ((numbers[0], main["first"], ""), (numbers[-1], "", main["last"])):
                if first or last:
                    section_of(transcluded(state["present"][n]["content"]), first, last)

    results = []
    for main in job["mains"][1:] + job["mains"][:1]:
        done = journal_rows(work, "完成").get(main["title"])
        if done or main.get("finished"):
            live = wiki.page(main["title"])
            if (not done or live["revid"] != done.get("revid")) and not EMBEDDED.search(live["content"] or ""):
                raise PublicationError(f"「{main['title']}」換過之後俾人改返，要人手睇過先繼續。")
            continue
        ready()
        result = write(main["title"], (work / main["file"]).read_text(encoding="utf-8"), MAIN_SUMMARY, check=ready,
                       base_revision=main["base_revision"])
        results.append(dict(title=main["title"], revid=result["revid"], previous=main["base_revision"], status=result["status"]))
        print(main["title"], result["revid"], flush=True)
    return dict(mains=results, improved=state["improved"], kept=state["kept"])


def verify(args) -> dict:
    """The main page must show exactly the text now stored in Page:, whoever improved it, and nothing twice."""
    work = Path(args.workdir).resolve()
    job = load_job(work)
    commons, wiki = _login(args.credentials)
    _check_files(commons, job["filename"], job["commons_sha1"], len(job["pages"]))
    wanted = {n: page_text(p, "帳號") for p, n in zip(job["pages"], job["sources"])}
    state = compare_existing(wiki, work, job["filename"], wanted)
    present = state["present"]
    missing = [n for n in wanted if n not in present]
    reports = []
    for main in job["mains"]:
        numbers, rows = job["sources"][main["begin"]:main["end"]], []
        for k, n in enumerate(numbers):
            if n in present:
                level = re.search(r'<pagequality level="([0-4])"', present[n]["content"])
                text = section_of(transcluded(present[n]["content"]), main["first"] if k == 0 else "", main["last"] if k == len(numbers) - 1 else "")
                rows.append((n, text, int(level[1]) if level else 1, n in job["excluded"]))
        data = wiki.request({"action": "parse", "page": main["title"], "prop": "text|revid|sections", "disableeditsection": 1})["parse"]
        rendered = data["text"] if isinstance(data["text"], str) else data["text"]["*"]
        regions = _containers(rendered)
        built = wiki.parse(simulate_raw(rows, job["filename"]), main["title"])
        expected, titles = _containers(built["html"]), _titles(built["sections"])
        listed = _titles([(int(x["level"]), x["line"]) for x in data.get("sections", [])])
        whole = wiki.parse((work / main["whole"]).read_text(encoding="utf-8"), main["title"])["html"]
        # A run of blank scans shows nothing; the site may or may not leave an empty box for it.
        got, want = [x for x in map(paragraphs, regions) if x], [x for x in map(paragraphs, expected) if x]
        outside = _NUMBER.sub("", rendered)
        for region in regions:
            outside = outside.replace(region, "")
        outside = _plain(outside)
        reports.append(dict(title=main["title"], revision=data["revid"], regions=len(regions), text_equal=bool(got) and got == want,
                            contents=len(listed), contents_equal=any(listed[k:k + len(titles)] == titles for k in range(len(listed) - len(titles) + 1)),
                            as_prepared=[p for x in got for p in x] == paragraphs(whole), leaks=[x for r in regions for x in leaks(r)],
                            repeated=[p[:20] for x in want for p in x if len(p) >= 30 and re.sub(r"\s+", "", p) in outside][:10]))
    others = bool(state["improved"] or state["kept"])
    report = dict(checked_utc=now(), title=job["title"], pages=len(present), missing=missing, mains=reports,
                  conflict=state["conflict"], improved=state["improved"], kept=state["kept"], update=state["update"],
                  page_revisions={str(n): row["revid"] for n, row in sorted(present.items())})
    report["ok"] = (not any(report[k] for k in ("missing", "conflict", "update"))
                    and all(x["text_equal"] and x["contents_equal"] and not x["leaks"] and not x["repeated"] and (x["as_prepared"] or others) for x in reports))
    json_write(work / "pages-verification.json", report)
    return report
