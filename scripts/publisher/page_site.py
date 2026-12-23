"""Compose Index, Page and rebuilt main-namespace text for the page-by-page edition."""
from __future__ import annotations

import difflib
import re
from typing import NamedTuple

from publisher.models import PublicationError

INDEX_FIELDS = ("Type", "Title", "Volume", "Language", "Author", "Translator", "Editor", "Illustrator", "Year",
                "Publisher", "Address", "Key", "Source", "Image", "Progress", "Volumes", "Pages", "Remarks", "Width", "Css")
ROBOT = "{{robot made}}"
EMBEDDED = re.compile(r"<pages\b|\{\{\s*(?:transclude pages|(?:#(?:section|lst):\s*)?Page:)", re.I)
_CROP_RE = re.compile(r"\{\{CSS image crop\n(?:\|[^\n]*\n)+\}\}")
_WRAP_RE = re.compile(r'<div style="max-width:100%; overflow-x:auto;">\n?|\n?</div>')
_ROBOT_RE = re.compile(r"\{\{\s*robot made\s*\}\}", re.I)
_FILE_RE = re.compile(r"\[\[(?:File|檔案|文件|Image):(?:[^\[\]]|\[\[[^\[\]]*\]\]|\[(?!\[)|\](?!\]))*\]\]", re.I)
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


class Picture(NamedTuple):
    """One image in reading order. ``box`` is set only for a crop and names exactly what it shows."""

    file: str
    page: int | None
    caption: str
    context: str = ""
    box: tuple | None = None


def pictures(text: str, title: str = "", group: bool = True) -> list[Picture]:
    """Images with the last few characters of book text before each, so that a moved image shows up.

    With ``group`` neighbouring crops of one scan count as the one facsimile they replace. Only our own
    text may be read that way; on a live page each crop counts by itself.
    """
    found = [(m.start(), m.end(), *image_key(m[0]), _caption(m[0]), None) for m in _FILE_RE.finditer(text)]
    for m in _CROP_RE.finditer(text):
        field = dict(re.findall(r"(?m)^\|\s*(\w+)\s*=\s*(.*?)\s*$", m[0]))
        found.append((m.start(), m.end(), field["Image"], int(field["Page"]) if field.get("Page") else None, field.get("Alt", ""),
                      tuple(field.get(k, "") for k in ("bSize", "cWidth", "cHeight", "oTop", "oLeft"))))
    out, end, name = [], None, re.sub(r"\s+", "", title)
    for start, stop, file, page, caption, box in sorted(found, key=lambda x: x[0]):
        near = end is not None and box and not _WRAP_RE.sub("", text[end:start]).strip()
        end = stop if box else None
        if group and near and out and (file, page, caption) == out[-1][:3]:
            continue
        before = re.sub(r"[\s\x02]+", "", "".join(layout(text[:start])))
        out.append(Picture(file, page, caption, (before[len(name):] if name and before.startswith(name) else before)[-12:], box))
    return out


def images(text: str) -> list[tuple[str, int | None, str]]:
    """Every image in reading order as (file, scan page, caption)."""
    return [tuple(row[:3]) for row in pictures(text)]


def _same_picture(live: Picture, ours: Picture) -> bool:
    """A whole scan on the live page may become our crop; a crop there is ours only if it shows the same box."""
    return live[:2] == ours[:2] and live.box in (None, ours.box)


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
    """Paragraphs, rows and spacing as readers see them, ignoring images and wrappers.

    A large centred title keeps a mark, so that centring an ordinary paragraph counts as a change.
    """
    text = _WRAP_RE.sub("", strip_images(text))
    text = re.sub(r"(?m)^(?:= (.+) =|\{\{center\|\{\{x-larger\|(.+)\}\}\}\})$", lambda m: "\x02" + (m[1] or m[2]), text)
    text = re.sub(r"(?m)[ \t]+$", "", text)
    # A newline after <br> is invisible unless it starts a list item, cell, row, heading or paragraph.
    text = re.sub(r"<br\s*/?>[ \t]*(?:\n(?![\n*#:;|!={]))?", "<br />", text)
    return [block for block in re.split(r"\n{2,}", text.strip("\n")) if block.strip()]


def split_body(rest: str, whole: str, filename: str, ours=()) -> tuple[str, str]:
    """Find where the old body ends by its last book paragraph, then skip appended facsimiles.

    ``ours`` are (file, page) of every image in our copies: those belong to the book even when they are
    separate uploads, and must not stay behind below the transclusion.
    """
    last = next(line for line in reversed(_WRAP_RE.sub("", strip_images(whole)).splitlines()) if line.strip())
    if last == "|}":
        at = rest.rfind("\n|}") + 3 if "\n|}" in rest else -1
    else:
        lines = [m.end() for m in re.finditer(r"(?m)^" + re.escape(last) + r"$", rest)]
        found = rest.rfind(last) if len(last) >= 12 else -1
        at = lines[-1] if lines else found + len(last) if found >= 0 else -1
    if at < 0:
        raise PublicationError("主頁現版搵唔到書末，要人手核對。")
    if not re.compile(r"(?:[ \t]|</div>|<br ?/?>)*(?:\n|\Z)").match(rest, at):
        raise PublicationError("書末最後一句後面有其他字，要人手核對。")
    end = re.compile(r"\s*(?:</div>\s*)*").match(rest, at).end()
    while True:
        image = _FILE_RE.match(rest, end)
        key = image_key(image[0]) if image else None
        if not image or not (key in ours or key[0] == filename and key[1] is not None):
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
    # Scrolling boxes around wide tables come off first; the clean-up below would hide them from the pattern.
    old, new = _WRAP_RE.sub("", old), _WRAP_RE.sub("", new)
    adopted = _WRAP_RE.sub("", adopted) if adopted is not None else None
    # Spaces inside heading marks are not shown to readers.
    old, new = (re.sub(r"(?m)^(={1,6})[ \t]*(\S.*?)[ \t]*\1[ \t]*$", r"\1 \2 \1", x) for x in (old, new))
    # A trailing semicolon in a style, or extra blanks between tags, changes nothing on the page.
    old, new = (re.sub(r"> {2,}<", "> <", re.sub(r'(style="[^"]*?);"', r'\1"', x)) for x in (old, new))
    if adopted is not None:
        adopted = re.sub(r"> {2,}<", "> <", re.sub(r'(style="[^"]*?);"', r'\1"', adopted))
    # Punctuation written as a character reference reads the same.
    old, new = (re.sub(r"&#(39|45|59);", lambda m: chr(int(m[1])), x) for x in (old, new))
    if adopted is not None:
        adopted = re.sub(r"&#(39|45|59);", lambda m: chr(int(m[1])), adopted)
    live, base = layout(old), layout(new)
    final = layout(adopted) if adopted is not None else None
    if title:
        title = base[0][1:] if base and base[0].startswith("\x02") else title

        def opens(rows, n=1):
            return [x.lstrip("\x02") for x in (rows or [])[:n]] == [title] * n
        # The published page shows the title in its header, so the first of our title lines may be missing there.
        if not opens(live) or opens(base, 2) and not opens(live, 2):
            base = base[1:] if opens(base) else base
            final = final[1:] if opens(final) else final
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
            out.append(_excerpt("\n\n".join(live[j1:j2]), "\n\n".join(base[i1:i2])))
    return out[:limit]


def _excerpt(live: str, ours: str, size: int = 400) -> dict:
    """Both sides from just before the first character that differs, so a long paragraph still shows why."""
    first = next((i for i, (a, b) in enumerate(zip(live, ours)) if a != b), min(len(live), len(ours)))
    start = max(0, first - 40)
    cut = lambda text: (("…" if start else "") + text[start:start + size] + ("…" if len(text) > start + size else "")).replace("\x02", "")
    return dict(現版=cut(live), 新稿=cut(ours))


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


def labels(listed: str, numbers) -> dict[int, str]:
    """What the index page calls each scan; the page numbers beside the text use the same names."""
    starts, names = {}, {}
    for a, b, value, name in re.findall(r' (\d+)(?:to(\d+))?=(?:(\d+)|"([^"]*)")', listed):
        if value:
            starts[int(a)] = int(value)
        else:
            names.update(dict.fromkeys(range(int(a), int(b or a) + 1), name))
    out = {}
    for n in numbers:
        at = max((x for x in starts if x <= n), default=1)
        out[n] = names.get(n, str(starts.get(at, 1) + n - at))
    return out


class SplitFile(str):
    """A scan kept in several files one after another. It reads as the first file's name; pages count on through all of them."""

    parts: list[tuple[str, str, int]]

    def __new__(cls, parts):
        self = super().__new__(cls, parts[0][0])
        self.parts = [tuple(x) for x in parts]
        return self


def scan_page(filename: str, n: int) -> str:
    """Title of the Page: entry for scan ``n`` of the whole book."""
    at = n
    for name, _, count in getattr(filename, "parts", None) or [(filename, "", None)]:
        if count is None or at <= count:
            return f"Page:{name}/{at}"
        at -= count
    raise PublicationError(f"第 {n} 張超出原檔。")


def marker(filename: str, n: int, label: str | int) -> str:
    """The page number <pages> would print beside the text."""
    return f"<span>{{{{:MediaWiki:Proofreadpage_pagenum_template|page={scan_page(filename, n)}|num={label}}}}}</span>"


def embed(filename: str, sources: list[int], excluded=(), first: str = "", last: str = "", names=None, blank=()) -> str:
    """Transclude every scan by name, in reading order; duplicate scans are transcribed but not transcluded.

    <pages> keeps headings out of the table of contents beside the text, and {{transclude pages}} joins the lines
    of a table and fails after about 250 scans. ``first`` and ``last`` name the one section wanted from the first
    and from the last page. Scans in ``blank`` show no page number, as with <pages>.
    """
    if first and last and len(sources) == 1 and first != last:
        raise PublicationError("同一張唔可以橫跨兩個分段。")
    out = []
    for k, n in enumerate(sources):
        if n in excluded:
            continue
        part = (first if k == 0 else "") or (last if k == len(sources) - 1 else "")
        body = f"{{{{#section:{scan_page(filename, n)}|{part}}}}}" if part else f"{{{{{scan_page(filename, n)}}}}}"
        out.append(("" if n in blank else marker(filename, n, (names or {}).get(n, n))) + body)
    # The comments only put each scan on its own line for whoever edits the page.
    return '<div class="prp-pages-output" lang="zh-Hant">\n' + "<!--\n-->".join(out) + "\n</div>" if out else ""


def rebuild_main(live: str, whole: str, filename: str, sources: list[int], title: str = "", head_edits=(),
                 excluded=(), previous: str | None = None, embedded: str | None = None, dropped=()) -> dict:
    """Replace only the book text of the live page; everything around it stays byte for byte.

    ``previous`` is the wikitext of the copy that was published. Comparing the live page with it
    shows what other editors changed, separately from corrections made to the new copy.
    ``dropped`` are our own facsimiles, as (file, page, caption), that were reviewed and are not carried over.
    """
    if EMBEDDED.search(live):
        raise PublicationError("主頁已經有嵌入，要人手處理。")
    known = previous if previous is not None else whole
    head, rest = split_head(live)
    head = edit_head(head, list(head_edits))
    before, new = pictures(known, title), pictures(whole)
    ours = {row[:2] for row in before + new} | {tuple(row[:2]) for row in dropped}
    try:
        body, tail = split_body(rest, known, filename, ours)
    except PublicationError as error:
        try:
            body, tail = split_body(rest, whole, filename, ours)
        except PublicationError:
            raise error from None
    added = not _ROBOT_RE.search(head + tail)
    if added:
        at = re.search(r"\{\{\s*(?:collection )?header\b", head, re.I).start()
        end = _template_end(head, at)
        head = head[:end] + "\n" + ROBOT + head[end:]
    # Readers expect the scan at the top; a root page that only named it in the notes gets the usual box.
    boxed = any(re.search(r"\|\s*thumb\b|封面\]\]", x[0]) for x in _FILE_RE.finditer(head))
    if title and "/" not in title and not boxed:
        head = f"{head.rstrip()}\n\n[[File:{filename}|thumb|{title}原文掃描]]"
    # MobileFrontend lifts the first top-level paragraph above the images; without this line it takes the licence label.
    pointer = f"本書文字嵌入自[[Index:{filename}|逐頁校對頁]]，歡迎對照掃描修訂。"
    text = "\n\n".join(x for x in (head.rstrip(), pointer, embedded or embed(filename, sources, excluded), tail.strip()) if x)
    now = pictures(body, title, group=False)
    attached = [row for row in now if row.box is None and row.file == filename and row.page
                and row.caption == f"第{row.page}張原圖" and row[:3] not in {x[:3] for x in before}]
    settled, retired, left = [], [], [tuple(x) for x in dropped]
    for row in now:
        if row.box is None and row[:3] in left:
            left.remove(row[:3])
            retired.append(row[:3])
        elif row not in attached:
            settled.append(row)
    attached = [row for row in attached if row[:3] not in retired]
    # Every live image needs a counterpart in what we published, and every image we show needs one on the live page.
    pool, foreign, others = list(before), [], []
    for row in settled:
        twin = next((x for x in pool if _same_picture(row, x)), None)
        if twin is None:
            foreign.append(row[:3])
        else:
            pool.remove(twin)
            others.append(row)
    if len({row.page for row in attached}) != len(attached):
        foreign += [row[:3] for row in attached]
    paired = list(before)
    for row in pool:
        paired.remove(row)
    here, unmet = list(others), []
    for row in new:
        twin = next((x for x in here if _same_picture(x, row)), None)
        if twin is None:
            unmet.append(row[:3])
        else:
            here.remove(twin)
    moved = [(tuple(a[:4]), tuple(b[:4])) for a, b in zip(others, paired) if a[:4] != b[:4]]
    return dict(text=text, removed=body, robot_added=added, differences=differences(body, known, title, adopted=whole),
                corrections=differences(known, whole, title, limit=400) if previous is not None else [],
                facsimiles_removed=[row.page for row in attached], facsimiles_retired=retired, foreign_images=foreign,
                images_added=unmet, taken_down=[row[:3] for row in pool], image_changes=moved,
                tail_images=[row[:3] for row in pictures(tail, group=False) if row[:2] in ours],
                stale_notes=re.findall(r"[^。\n]*(?:原圖|原頁|附圖|書影)[^。\n]*。", head) if attached or retired else [])


def simulate(pages: list[dict], filename: str, sources: list[int], first: str = "", last: str = "") -> str:
    """The text MediaWiki sees once embed() is expanded, for write-free previews."""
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
    text = ""
    for n, body, level, excluded in rows:
        if excluded:
            continue
        if re.match(r"\{\||[:;#*]", body):
            body = "\n" + body
        text += (marker(filename, n, n) if level else "") + body
    return '<div class="prp-pages-output" lang="zh-Hant">\n' + text + "\n</div>" if text else ""


def transcluded(stored: str) -> str:
    """What is transcluded from one stored Page:, whoever edited it last."""
    return re.sub(r"<noinclude>.*?</noinclude>", "", stored, flags=re.S).rstrip()
