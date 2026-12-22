"""Compose Index, Page and rebuilt main-namespace text for the page-by-page edition."""
from __future__ import annotations

import difflib
import re

from publisher.models import PublicationError

INDEX_FIELDS = ("Type", "Title", "Volume", "Language", "Author", "Translator", "Editor", "Illustrator", "Year",
                "Publisher", "Address", "Key", "Source", "Image", "Progress", "Volumes", "Pages", "Remarks", "Width", "Css")
ROBOT = "{{robot made}}"
_CROP_RE = re.compile(r"\{\{CSS image crop\n(?:\|[^\n]*\n)+\}\}")
_WRAP_RE = re.compile(r'<div style="max-width:100%; overflow-x:auto;">\n?|\n?</div>')
_ROBOT_RE = re.compile(r"\{\{\s*robot made\s*\}\}", re.I)
_FILE_RE = re.compile(r"\[\[(?:File|檔案|文件|Image):(?:[^\[\]]|\[\[[^\[\]]*\]\])*\]\]", re.I)
_PAGE_RE = re.compile(r'\A<noinclude><pagequality level="([0-4])" user="([^"]*)" />(.*?)</noinclude>(.*)<noinclude>(.*?)</noinclude>\s*\Z', re.S)


def level_of(page: dict) -> int:
    """0 only for truly empty scans; machine text is always 1, never higher."""
    return 1 if page["body"] else 0


def page_text(page: dict, user: str) -> str:
    """Stored form of one Page: entry. Machine text is never marked above level 1."""
    if not user or any(c in user for c in '"<>|@'):
        raise PublicationError("維基帳號名有誤。")
    level = level_of(page)
    return (f'<noinclude><pagequality level="{level}" user="{user}" />{page["header"]}</noinclude>'
            f'{page["lead"]}{page["body"]}{page["tail"]}<noinclude>{page["footer"]}</noinclude>')


def parse_page(text: str) -> dict:
    match = _PAGE_RE.match(text)
    if not match:
        raise PublicationError("Page: 內容格式不明。")
    return dict(level=int(match[1]), user=match[2], header=match[3], body=match[4], footer=match[5])


def same_page(left: str, right: str) -> bool:
    """Compare stored pages; MediaWiki may trim trailing whitespace of each field."""
    a, b = parse_page(left), parse_page(right)
    return all((a[k].rstrip() if isinstance(a[k], str) else a[k]) == (b[k].rstrip() if isinstance(b[k], str) else b[k])
               for k in ("level", "header", "body", "footer"))


def runs_of(numbers: list[int]) -> list[list[int]]:
    """Group source pages, in reading order, into ascending runs (at most 1000) and descending runs.

    <pages> cannot count down, so descending runs are transcluded page by page.
    """
    runs: list[list[int]] = []
    for n in numbers:
        run = runs[-1] if runs else None
        if run and n == run[-1] + 1 and (len(run) == 1 or run[0] < run[-1]) and len(run) < 1000:
            run.append(n)
        elif run and n == run[-1] - 1 and (len(run) == 1 or run[0] > run[-1]):
            run.append(n)
        else:
            runs.append([n])
    return runs


def pagelist(total: int, folio: dict | None, sources: list[int]) -> str:
    """Map source pages to printed folios; pages without a known folio show a dash."""
    if not folio or not folio.get("pages"):
        return "<pagelist />"
    if len(sources) != total:
        raise PublicationError("張次對照唔齊。")
    printed: dict[int, str | int] = {}
    for scan, row in folio["pages"].items():
        value = row.get("folio")
        if not 1 <= int(scan) <= total:
            raise PublicationError(f"頁碼表第 {scan} 張超出原檔。")
        if value is not None and not isinstance(value, (int, str)) or isinstance(value, bool):
            raise PublicationError(f"頁碼表第 {scan} 張嘅值唔明。")
        if value is not None:
            printed[sources[int(scan) - 1]] = value
    parts, n, previous = [], 1, None
    while n <= total:
        value = printed.get(n)
        if isinstance(value, int):
            if not (isinstance(previous, int) and value == previous + 1):
                parts.append(f"{n}={value}")
            previous = value
            n += 1
            continue
        end = n
        if value is None:
            while end < total and printed.get(end + 1) is None:
                end += 1
            label = "–"
        else:
            label = str(value)
            if re.search(r"[\[\]{}().'\"|<>]", label):
                label = "–"
        parts.append(f'{n}="{label}"' if end == n else f'{n}to{end}="{label}"')
        previous = None
        n = end + 1
    return "<pagelist " + " ".join(parts) + " />"


def index_text(fields: dict, pages: str, categories=()) -> str:
    data = {"Type": "book", "Language": "zh-hant", "Source": "pdf", "Image": "1", "Progress": "C", **fields, "Pages": pages}
    unknown = set(data) - set(INDEX_FIELDS)
    if unknown:
        raise PublicationError(f"索引頁冇呢啲欄位：{sorted(unknown)}")
    return ("{{:MediaWiki:Proofreadpage_index_template\n" + "".join(f"|{k}={data.get(k, '')}\n" for k in INDEX_FIELDS) + "}}"
            + "".join(f"\n[[Category:{c}]]" for c in categories))


def _template_end(text: str, start: int) -> int:
    depth, i = 0, start
    while i < len(text):
        if text.startswith("{{", i):
            depth, i = depth + 1, i + 2
        elif text.startswith("}}", i):
            depth, i = depth - 1, i + 2
            if not depth:
                return i
        else:
            i += 1
    raise PublicationError("主頁頁首模板未閂。")


def split_head(text: str) -> tuple[str, str]:
    """Separate leading templates and the scan thumbnail from everything below them."""
    pos, seen_header = 0, False
    while True:
        gap = re.compile(r"\s*").match(text, pos).end()
        if text.startswith("{{", gap):
            name = re.match(r"\{\{\s*([^|}\n]+)", text[gap:])[1].strip().casefold()
            if name.replace("_", " ") not in ("header", "collection header", "robot made", "noteta"):
                break
            seen_header |= "header" in name
            pos = _template_end(text, gap)
            continue
        image = _FILE_RE.match(text, gap)
        if image and seen_header and re.search(r"\|\s*thumb\b|封面\]\]", image[0]):
            pos = image.end()
        break
    if not seen_header:
        raise PublicationError("主頁搵唔到頁首模板。")
    return text[:pos], text[pos:]


def strip_images(text: str) -> str:
    return _CROP_RE.sub("", _FILE_RE.sub("", text))


def placed_images(text: str, title: str = "") -> list[tuple[str, int | None, str, str]]:
    """Images with the last few characters of book text before each, so that a moved image shows up."""
    out, rows = [], images(text)
    spots = sorted([m.start() for m in _FILE_RE.finditer(text)] + [m.start() for m in _CROP_RE.finditer(text)])
    for row, at in zip(rows, spots):
        before, name = re.sub(r"\s+", "", "".join(layout(text[:at]))), re.sub(r"\s+", "", title)
        out.append((*row, (before[len(name):] if name and before.startswith(name) else before)[-12:]))
    return out


def images(text: str) -> list[tuple[str, int | None, str]]:
    """Every image in order as (file, scan page, caption or alternative text)."""
    found = [(m.start(), *image_key(m[0]), _caption(m[0])) for m in _FILE_RE.finditer(text)]
    for m in _CROP_RE.finditer(text):
        field = dict(re.findall(r"(?m)^\|\s*(\w+)\s*=\s*(.*?)\s*$", m[0]))
        found.append((m.start(), field["Image"], int(field["Page"]) if field.get("Page") else None, field.get("Alt", "")))
    return [row[1:] for row in sorted(found)]


def _caption(link: str) -> str:
    keep = [p for p in link[2:-2].split("|")[1:] if not re.fullmatch(r"\s*(?:page\s*=\s*\d+|\d*x?\d+px|frameless|frame|thumb|center|left|right|none|border|upright(?:=[\d.]+)?)\s*", p)]
    return " ".join(dict.fromkeys(re.sub(r"^alt=", "", p).strip() for p in keep))


def crop(filename: str, page: int, box: list[int], size: list[int], alt: str, width: int, limit: int) -> str:
    """A CSS crop of one scan page. ``box`` is left, top, right, bottom in pixels of a ``size`` image."""
    left, top, right, bottom = box
    if not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]):
        raise PublicationError(f"第 {page} 張裁圖範圍有誤。")
    base = min(limit, round(width * size[0] / (right - left)))
    k = base / size[0]
    alt = re.sub(r"[|{}\[\]\n]", " ", alt).strip()
    rows = dict(Image=filename, bSize=base, cWidth=round((right - left) * k), cHeight=round((bottom - top) * k),
                oTop=round(top * k), oLeft=round(left * k), Location="center", Alt=alt, Page=page)
    return "{{CSS image crop\n" + "".join(f"|{a} = {b}\n" for a, b in rows.items()) + "}}"


def layout(text: str) -> list[str]:
    """Paragraphs, rows and spacing as readers see them, ignoring images and wrappers."""
    text = _WRAP_RE.sub("", strip_images(text))
    text = re.sub(r"(?m)^(?:= (.+) =|\{\{center\|\{\{x-larger\|(.+)\}\}\}\})$", lambda m: m[1] or m[2], text)
    text = re.sub(r"(?m)[ \t]+$", "", text)
    return [block for block in re.split(r"\n{2,}", text.strip("\n")) if block.strip()]


def split_body(rest: str, whole: str, filename: str) -> tuple[str, str]:
    """Find where the old body ends by its last book paragraph, then skip appended facsimiles."""
    last = next(line for line in reversed(strip_images(whole).splitlines()) if line.strip())
    if last == "|}":
        at = rest.rfind("\n|}") + 3 if "\n|}" in rest else -1
    else:
        found = rest.rfind(last)
        at = found + len(last) if found >= 0 else -1
    if at < 0:
        raise PublicationError("主頁現版搵唔到書末，要人手核對。")
    end = re.compile(r"\s*(?:</div>\s*)*").match(rest, at).end()
    while True:
        image = _FILE_RE.match(rest, end)
        if not image or image_key(image[0])[0] != filename or image_key(image[0])[1] is None:
            return rest[:end], rest[end:]
        end = re.compile(r"\s*").match(rest, image.end()).end()


def _steps(a: list[str], b: list[str]):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()


def differences(old: str, new: str, title: str = "", limit: int = 40, adopted: str | None = None) -> list[dict]:
    """List every change in text, paragraphing or spacing. Only the opening book title is expected.

    ``old`` is the live page and ``new`` the copy published before. With ``adopted`` (the corrected
    copy) this is a three-way comparison: a change by others is settled only when the corrected copy
    makes the same change at the same place. The same words elsewhere in the book do not count.
    """
    live, base = layout(old), layout(new)
    final = layout(adopted) if adopted is not None else None
    if title and live[:1] != [title]:
        base = base[1:] if base[:1] == [title] else base
        final = final[1:] if final and final[:1] == [title] else final
    whole_step, single = {}, {}
    for op, i1, i2, k1, k2 in _steps(base, final) if final is not None else ():
        if op != "equal":
            whole_step[i1, i2] = final[k1:k2]
        if op == "equal" or i2 - i1 == k2 - k1:
            single.update({i: final[k1 + i - i1] for i in range(i1, i2)})
    out = []
    for op, i1, i2, j1, j2 in _steps(base, live):
        if op == "equal":
            continue
        settled = whole_step.get((i1, i2)) == live[j1:j2] or (
            i2 - i1 == j2 - j1 and all(single.get(i) == live[j1 + i - i1] for i in range(i1, i2)))
        if final is None or not settled:
            out.append(dict(現版="\n\n".join(live[j1:j2])[:400], 新稿="\n\n".join(base[i1:i2])[:400]))
    return out[:limit]


def headings(whole: str, levels=(2, 3)) -> list[tuple[int, str, str]]:
    """Return (level, link target, label); repeated headings take MediaWiki's _2, _3 suffixes."""
    seen: dict[str, int] = {}
    out = []
    for match in re.finditer(r"(?m)^(={2,6}) (.+) \1$", whole):
        label = re.sub(r"<ref\b.*?</ref>|<br ?/?>|</?\w+[^>]*>", "", _FILE_RE.sub("", match[2])).strip()
        key = re.sub(r"[\s_]+", " ", label).casefold()
        seen[key] = seen.get(key, 0) + 1
        target = label + (f"_{seen[key]}" if seen[key] > 1 else "")
        if len(match[1]) in levels and label:
            out.append((len(match[1]), target, label))
    return out


def contents(whole: str) -> str:
    rows = headings(whole)
    if len(rows) < 2:
        return ""
    lines, open_levels = [], []
    for level, target, label in rows:
        while open_levels and open_levels[-1] >= level:
            open_levels.pop()
        open_levels.append(level)
        lines.append("*" * len(open_levels) + f" [[#{target}|{label}]]")
    lines = "\n".join(lines)
    return "{{Auxiliary Table of Contents/s|style=display:flow-root}}\n" + lines + "\n{{Auxiliary Table of Contents/e}}"


def image_key(link: str) -> tuple[str, int | None]:
    """Identify an image by file and scan page, ignoring size, caption and alternative text."""
    parts = link[2:-2].split("|")
    page = next((int(p.split("=", 1)[1]) for p in parts[1:] if re.fullmatch(r"\s*page\s*=\s*\d+\s*", p)), None)
    return parts[0].split(":", 1)[1].replace("_", " ").strip(), page


def edit_head(head: str, edits: list[dict]) -> str:
    """Apply reviewed replacements to the header, e.g. notes about facsimiles that are now gone."""
    for row in edits:
        if head.count(row["原文"]) != 1:
            raise PublicationError(f"頁首要改嘅字句唔係啱啱出現一次：{row['原文'][:30]}")
        head = head.replace(row["原文"], row["改做"])
    return head


def embed(filename: str, sources: list[int], excluded=(), first: str = "", last: str = "") -> str:
    """One <pages> tag per ascending run; duplicate scans are transcribed but not transcluded.

    ``first`` and ``last`` name the section to start from on the first page and to stop after on the last.
    """
    runs = runs_of(sources)
    out = []
    for k, numbers in enumerate(runs):
        a, b = numbers[0], numbers[-1]
        begin, stop = first if k == 0 else "", last if k == len(runs) - 1 else ""
        if b < a:
            if begin or stop:
                raise PublicationError("倒讀部分唔可以再分章。")
            pages = "".join(f"{{{{Page:{filename}/{n}}}}}" for n in numbers if n not in excluded)
            out.append(f'<div class="prp-pages-output" lang="zh-Hant">\n{pages}\n</div>')
            continue
        skip = [n for n in sorted(excluded) if a <= n <= b]
        if len(skip) == b - a + 1:
            continue
        extra = f' exclude="{",".join(map(str, skip))}"' if skip else ""
        if begin and begin == stop and a == b:
            extra += f' onlysection="{begin}"'
        else:
            extra += (f' fromsection="{begin}"' if begin else "") + (f' tosection="{stop}"' if stop else "")
        out.append(f'<pages index="{filename}" from="{a}" to="{b}"{extra} />')
    return "\n\n".join(out)


def rebuild_main(live: str, whole: str, filename: str, sources: list[int], title: str = "", head_edits=(),
                 excluded=(), previous: str | None = None, embedded: str | None = None) -> dict:
    """Replace only the book text of the live page; everything around it stays byte for byte.

    ``previous`` is the wikitext of the copy that was published. Comparing the live page with it
    shows what other editors changed, separately from corrections made to the new copy.
    """
    if re.search(r"<pages\b|\{\{\s*transclude pages", live, re.I):
        raise PublicationError("主頁已經有嵌入，要人手處理。")
    known = previous if previous is not None else whole
    head, rest = split_head(live)
    head = edit_head(head, list(head_edits))
    try:
        body, tail = split_body(rest, known, filename)
    except PublicationError:
        body, tail = split_body(rest, whole, filename)
    added = not _ROBOT_RE.search(head + tail)
    if added:
        at = re.search(r"\{\{\s*(?:collection )?header\b", head, re.I).start()
        end = _template_end(head, at)
        head = head[:end] + "\n" + ROBOT + head[end:]
    # MobileFrontend lifts the first top-level paragraph above the images; without this line it takes the licence label.
    pointer = f"本書文字嵌入自[[Index:{filename}|逐頁校對頁]]，歡迎對照掃描修訂。"
    text = "\n\n".join(x for x in (head.rstrip(), pointer, contents(whole), embedded or embed(filename, sources, excluded), tail.strip()) if x)
    before, now, new = placed_images(known, title), placed_images(body, title), images(whole)
    attached = [row for row in now if row[0] == filename and row[1] and re.fullmatch(rf"第{row[1]}張原圖", row[2])
                and row[:3] not in {x[:3] for x in before}]
    settled = [row for row in now if row not in attached]
    shown = {row[:2] for row in settled}
    taken_down = [row[:3] for row in before if row[:2] not in shown]
    before = [row for row in before if row[:2] in shown]
    keys = [row[:2] for row in before]
    foreign = []
    for row in settled:
        if row[:2] in keys:
            keys.remove(row[:2])
        else:
            foreign.append(row[:3])
    if len({row[1] for row in attached}) != len(attached):
        foreign += [row[:3] for row in attached]
    others = list(settled)
    for row in foreign:
        at = next((i for i, x in enumerate(others) if x[:3] == row), None)
        if at is not None:
            others.pop(at)
    return dict(text=text, removed=body, robot_added=added, differences=differences(body, known, title, adopted=whole),
                corrections=differences(known, whole, title, limit=400) if previous is not None else [],
                facsimiles_removed=[row[1] for row in attached], foreign_images=foreign,
                images_added=[row for row in new if row[:2] not in {r[:2] for r in before} | {r[:2] for r in taken_down}],
                taken_down=taken_down,
                image_changes=[] if others == before else [(a, b) for a, b in zip(others, before) if a != b] or [(len(others), len(before))],
                stale_notes=re.findall(r"[^。\n]*(?:原圖|原頁|附圖|書影)[^。\n]*。", head) if attached else [])


def seams(pages: list[dict], sources: list[int]) -> list[int]:
    """Scans where a new transcluded run starts in the middle of a paragraph, list or table."""
    bad, at = [], 0
    for run in runs_of(sources):
        if at:
            following = next((p for p in pages[at:] if p["body"] and not p.get("excluded")), None)
            if following is not None and (following["join"] not in ("block", "start") or following["header"]):
                bad.append(pages[at]["scan"])
        at += len(run)
    return bad


def simulate(pages: list[dict], filename: str, sources: list[int], first: str = "", last: str = "") -> str:
    """Reproduce the string ProofreadPage builds for each <pages> run, for write-free previews."""
    rows = []
    for i, (page, n) in enumerate(zip(pages, sources)):
        text = (page["lead"] + page["body"] + page["tail"]).rstrip()
        rows.append((n, "" if page.get("excluded") else section_of(text, first if i == 0 else "", last if i == len(pages) - 1 else ""),
                     level_of(page), bool(page.get("excluded"))))
    return simulate_raw(rows, filename)


def section_of(text: str, first: str = "", last: str = "") -> str:
    """The part of a stored page that fromsection/tosection leaves in; the tags themselves are invisible."""
    if first:
        at = text.find(f'<section begin="{first}" />')
        if at < 0:
            raise PublicationError(f"逐頁頁面冇分段「{first}」。")
        text = text[at:]
    if last:
        at = text.find(f'<section end="{last}" />')
        if at < 0:
            raise PublicationError(f"逐頁頁面冇分段「{last}」。")
        text = text[:at]
    return re.sub(r'<section (?:begin|end)="[^"]*" />', "", text)


def simulate_raw(rows: list[tuple[int, str, int, bool]], filename: str) -> str:
    """``rows`` are (scan page, transcluded text, quality level, excluded) in reading order."""
    out, at = [], 0
    for numbers in runs_of([row[0] for row in rows]):
        text, down = "", numbers[-1] < numbers[0]
        for n, body, level, excluded in rows[at : at + len(numbers)]:
            if excluded:
                continue
            if re.match(r"\{\||[:;#*]", body):
                body = "\n" + body
            if level and not down:
                text += (f"<span>{{{{:MediaWiki:Proofreadpage_pagenum_template|page=Page:{filename}/{n}|num={n}"
                         f"|formatted={n}|quality={level}}}}}</span>")
            text += body
        at += len(numbers)
        if text:
            out.append('<div class="prp-pages-output" lang="zh-Hant">\n' + text + "\n</div>")
    return "\n\n".join(out)


def transcluded(stored: str) -> str:
    """What <pages> takes from one stored Page:, whoever edited it last."""
    return re.sub(r"<noinclude>.*?</noinclude>", "", stored, flags=re.S).rstrip()
