"""Append missing end matter to an existing ProofreadPage edition without rewriting its Page: texts."""
from __future__ import annotations

import json
from pathlib import Path
import re

from md_wikitext import canonical_text, source_html
from publisher.coverage import prepare_coverage, recheck
from publisher.models import (PublicationError, checked_local, clients, digest,
                              file_record, json_write, now, publication_equal)
from publisher.media import resolve_pdf
from privacy_guard import check_outbound_text


def reconnect(base, filename, pages):
    """Preserve the existing transclusions, adding only an independently reviewed suffix."""
    if any(c in filename for c in '<>"[]|\n{}') or not filename.lower().endswith(".pdf"):
        raise PublicationError("原件檔名有誤。")
    if [row["scan"] for row in pages] != list(range(1, len(pages)+1)):
        raise PublicationError("原件張次未齊或有重複。")
    matches = list(re.finditer(r'<pages\s+index="([^"]+)"\s+from="(\d+)"\s+to="(\d+)"\s*/>', base))
    if not matches or len(matches) != len(re.findall(r'<pages\b', base, re.I)):
        raise PublicationError("現有轉錄範圍須人工核對。")
    stop = 0
    for m in matches:
        if m[1] != filename or int(m[2]) != stop + 1 or int(m[3]) < int(m[2]):
            raise PublicationError("現有轉錄唔連續或屬於其他版本。")
        stop = int(m[3])
    if stop >= len(pages):
        raise PublicationError("書末冇待接入嘅頁。")
    tail = []
    first = None
    for row in pages[stop:]:
        n = row["scan"]
        if row["kind"] == "image":
            if first is not None:
                tail.append(f'<pages index="{filename}" from="{first}" to="{n-1}" />')
                first = None
            tail.append(f'[[File:{filename}|page={n}|frameless|480px|alt=第{n}頁原圖]]')
        elif first is None:
            first = n
    if first is not None:
        tail.append(f'<pages index="{filename}" from="{first}" to="{len(pages)}" />')
    for row in pages:
        if row["facsimile"] and not (row["kind"] == "image" and row["scan"] > stop):
            n = row["scan"]
            tail.append(f'[[File:{filename}|page={n}|frameless|480px|alt=第{n}頁原圖]]')
    pos = matches[-1].end()
    return base[:pos] + "\n\n" + "\n\n".join(tail) + base[pos:], stop


def versions(wiki, filename, pages, accepted):
    """Lock every Page revision, including blank pages. Never promote their quality levels."""
    names = [f'Page:{filename}/{p["scan"]}' for p in pages]
    actual = {}
    if not isinstance(accepted, dict) or len(accepted) != len(names):
        raise PublicationError("逐頁版本表唔齊。")
    for start in range(0, len(names), 40):
        batch = names[start:start+40]
        data = wiki.request({"action":"query", "prop":"revisions", "rvprop":"ids|content",
                             "rvslots":"main", "titles":"|".join(batch)})
        for entry in wiki._pages(data):
            if "missing" in entry or entry["title"] not in batch:
                raise PublicationError("轉錄頁不存在或頁名有異。")
            rev = entry["revisions"][0]
            slot = rev["slots"]["main"]
            content = slot.get("content", slot.get("*", ""))
            n = int(entry["title"].rsplit("/",1)[-1])
            body = re.sub(r'<noinclude>.*?</noinclude>', '', content, flags=re.I | re.S).strip()
            if bool(body) != (pages[n-1]["kind"] in {"text", "mixed", "missing"}):
                raise PublicationError(f"轉錄第 {n} 頁有待覆核。")
            actual[str(n)] = rev["revid"]
    if actual != accepted:
        raise PublicationError("逐頁修訂有變，請先重核。")


def extend(args):
    work = Path(args.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    title = args.title
    if not args.review:
        raise PublicationError("請提供逐頁核對記錄 --review。")
    if not title.strip() or any(c in title for c in "[]{}|<>:\n"):
        raise PublicationError("請用主名字空間書名。")
    check_outbound_text(title, field="書名", disallow_forge_urls=True)
    check_outbound_text(args.summary, field="編輯摘要", disallow_forge_urls=True)
    md = Path(args.markdown).resolve()
    manifest = json.loads(Path(args.review).read_text(encoding="utf-8"))
    meta = {"title":title}
    if (not isinstance(manifest.get("transclusion_evidence"), str)
            or not manifest["transclusion_evidence"].strip() or not manifest.get("revisions")
            or manifest.get("parts") or manifest.get("reading_order") or ":" in title):
        raise PublicationError("只可接返已有逐頁版嘅書尾，要有全冊對照記錄同修訂表。")
    commons, wiki = clients()
    pdf = resolve_pdf(args.pdf, work, commons, title, meta)
    if pdf["status"] != "reused":
        raise PublicationError("未能核實已上載嘅原件。")
    proof = prepare_coverage(args, pdf, md, title, meta, work)
    job = dict(schema_version=2, title=title, markdown=file_record(md), metadata=meta, pdf=pdf, coverage=proof)
    report = recheck(work, job)
    pages = report["pages"]
    name = pdf["filename"]
    before = wiki.page(title)
    if before["revid"] != args.base_revision:
        raise PublicationError("現版同指定版本唔相符。")
    proposed, stop = reconnect(before["content"], name, pages)
    check_outbound_text(proposed, field="正文", disallow_forge_urls=True)
    versions(wiki, name, pages, manifest["revisions"])
    preview = wiki.parse(proposed, title)["html"]
    def clean(html):
        return re.sub(r"\s+", "", canonical_text(html))
    rendered = clean(preview)
    old = clean(wiki.parse(before["content"], title)["html"])
    if not old or len(rendered) < len(old) or 'class="error' in preview:
        raise PublicationError("接入後主頁預演有誤。")
    source = Path(proof["inputs"]["source"]["path"])
    scans = re.split(r"<!-- scan \d+ -->", source.read_text(encoding="utf-8"))
    # Text elsewhere in the old volume cannot substitute for a missing suffix.
    pos = list(re.finditer(r'<pages\b[^>]+/>', before["content"]))[-1].end()
    extra = proposed[pos:pos + len(proposed) - len(before["content"])]
    suffix = clean(wiki.parse(extra, title)["html"])
    offset = 0
    for row in pages:
        n = row["scan"]
        if row["facsimile"] or (row["kind"] == "image" and n > stop):
            if f"/page{n}-" not in preview:
                raise PublicationError(f"主頁未載入第 {n} 張原圖。")
        if n > stop and row["kind"] not in {"image", "nonbook", "blank"}:
            sample = clean(source_html(scans[n].strip(), title=None))
            pos = suffix.find(sample, offset)
            if not sample or pos == -1 or sample not in rendered:
                raise PublicationError(f"未能逐字接回第 {n} 頁。")
            offset = pos + len(sample)
    saved = work / "publication.wikitext"
    if not args.update_existing:
        saved.write_text(proposed, encoding="utf-8")
        (work/"previous-page.wikitext").write_text(before["content"], encoding="utf-8")
        (work/"body-preview.html").write_text(preview, encoding="utf-8")
        json_write(work/"reviewed-transclusion.json", dict(base=before["revid"], sha256=digest(saved),
                   review=proof["inputs"]["review"]["sha256"], pdf=pdf["sha1"]))
        return
    if not (work/"reviewed-transclusion.json").is_file():
        raise PublicationError("請先預演接頁，再核對改動。")
    lock = json.loads((work/"reviewed-transclusion.json").read_text())
    checked_local(saved, lock["sha256"])
    if (saved.read_text() != proposed or lock["base"] != before["revid"]
            or lock["pdf"] != pdf["sha1"] or lock["review"] != proof["inputs"]["review"]["sha256"]):
        raise PublicationError("預演之後有改動，須重新核對。")
    recheck(work, job)
    _, writer = clients(args.credentials)
    writer.login()
    result = writer.edit(title, proposed, args.summary, base_revision=before["revid"],
                         base_timestamp=before["timestamp"], create_only=False)
    json_write(work/"published.json", result)
    current = wiki.page(title)
    if current["revid"] != result["revid"] or not publication_equal(current["content"], proposed):
        raise PublicationError("回讀版本有異。")
    versions(wiki, name, pages, manifest["revisions"])
    if clean(wiki.parse(current["content"], title)["html"]) != rendered:
        raise PublicationError("主頁回讀內容同預演唔相符。")
    json_write(work/"verification.json", dict(title=title, revision=current["revid"], checked_utc=now(),
               pages=len(pages), previous_last=stop, pdf_url=pdf["remote"]["url"], pdf_sha1=pdf["sha1"],
               transclusion_verified=True, publication_sha256=digest(saved)))
    print(result["revid"])
