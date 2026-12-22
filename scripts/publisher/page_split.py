"""Cut one converted book into ProofreadPage bodies at its ``<!-- scan N -->`` markers.

The book is converted once, with every marker carried through as a sentinel, and the
wikitext is cut afterwards. Converting page by page loses table rows and list levels.
Boundary markup follows zh.wikisource behaviour: ``<pages>`` joins pages with no
separator, strips trailing whitespace and puts a page-number span before each page.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

import md_wikitext as W
from md_wikitext import ConversionError, Node

MARK = re.compile(r"<!-- scan ([1-9]\d*|unknown) -->")
_MARKS = r"(?:<!-- scan (?:[1-9]\d*|unknown) -->)+"
_OWN = re.compile(r"[ \t]*" + _MARKS + r"[ \t]*")
_RULE = re.compile(r"\s{0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$")
_SENT = "[\U000F0001-\U000FFFFD]"
_BLOCK_START = re.compile(r"<(?:div|blockquote|ol|ul|p|pre|references)\b|\{\{center\||\[\[File:|----")
_HEADING = re.compile(r"(={1,6}) .* \1")
_TOKEN = re.compile(r"(?m)^\{\|[^\n]*|^\|\}|</?(?:strong|em|b|i|u|s|sup|sub|small|ol|ul|li|p|blockquote|div)\b[^>]*>")
_SOLID = {"tr", "li", "table", "ul", "ol"}
_ROWS = {"table", "tbody", "thead", "tfoot", "ul", "ol", "tr"}
NOP, NOPT = "{{nop}}", "{{nopt}}"


class PageSplitError(ConversionError):
    """The book cannot be cut at its markers without losing or changing text."""


def _attach(body: str) -> str:
    """Move marker-only lines to the end of the previous line so Markdown blocks stay whole."""
    out: list[str] = []
    for line in body.splitlines():
        if _OWN.fullmatch(line):
            marks, j = line.strip(), len(out) - 1
            while j >= 0 and not out[j].strip():
                j -= 1
            if j < 0 or _RULE.match(out[j]) or out[j].lstrip().startswith(("```", "~~~")):
                out += ["", marks, ""]
                continue
            prev = out[j].rstrip()
            if prev.lstrip().startswith("|") and prev.endswith("|") and not prev.endswith("\\|"):
                out[j] = prev[:-1] + marks + "|"
            else:
                out[j] += marks
            continue
        if line.lstrip().startswith("|"):
            line = re.sub(r"\|[ \t]*(" + _MARKS + r")[ \t]*$", r"\1|", line)
        out.append(line)
    return "\n".join(out) + "\n"


class _DOM(W._DOM):
    def handle_comment(self, data):
        match = re.fullmatch(r" scan (\d+|unknown) ", data)
        self.stack[-1].children.append(Node("#scan", {"n": match[1]}) if match else Node("#comment", {}))


def _is_mark(node) -> bool:
    return isinstance(node, Node) and node.tag == "#scan"


def _content(node, parent=None) -> bool:
    if isinstance(node, str):
        return bool(node.strip())
    if node.tag in ("#scan", "#comment", "br"):
        return False
    if node.tag in ("img", "hr") or "data-ws-ref" in node.attrs:
        return True
    if node.tag in _SOLID and parent in ("table", "tbody", "thead", "tfoot", "ul", "ol"):
        return True
    return any(_content(child, node.tag) for child in node.children)


def _hoist(node):
    """Lift markers sitting at the very start or end of an element out of that element."""
    kids = []
    for child in node.children:
        if isinstance(child, Node) and not child.tag.startswith("#") and child.children:
            before, child, after = _hoist(child)
            kids += before + [child] + after
        else:
            kids.append(child)
    if node.tag == "root":
        node.children = kids
        return [], node, []
    solid = [i for i, c in enumerate(kids) if not _is_mark(c) and _content(c, node.tag)]
    if not solid:
        node.children = [c for c in kids if not _is_mark(c)]
        return [], node, [c for c in kids if _is_mark(c)]
    first, last = solid[0], solid[-1]
    before = [c for c in kids[:first] if _is_mark(c)]
    after = [c for c in kids[last + 1:] if _is_mark(c)]
    node.children = [c for i, c in enumerate(kids) if not (_is_mark(c) and (i < first or i > last))]
    return before, node, after


def _drop_images(node, drop: set[str], dropped: list[str]) -> None:
    kept = []
    for child in node.children:
        if isinstance(child, Node):
            if child.tag == "img" and W._image_target(child) in drop:
                dropped.append(W._image_target(child))
                continue
            before = len(dropped)
            _drop_images(child, drop, dropped)
            if len(dropped) > before and child.tag in ("p", "div") and not _content(child):
                kept += [c for c in child.children if _is_mark(c)]
                continue
        kept.append(child)
    node.children = kept


def _plant(root) -> list[str]:
    """Replace markers with one-character sentinels; between rows/items they enter the next one."""
    numbers: list[str] = []

    def go(node):
        out, pending = [], []
        for child in node.children:
            if isinstance(child, Node) and child.tag == "#comment":
                continue
            if _is_mark(child):
                numbers.append(child.attrs["n"])
                (pending if node.tag in _ROWS else out).append(chr(0xF0000 + len(numbers)))
                continue
            if isinstance(child, Node):
                go(child)
                if pending:
                    target = child
                    if target.tag in ("tbody", "thead", "tfoot"):
                        target = next(x for x in target.children if isinstance(x, Node))
                    if target.tag == "tr":
                        target = next(x for x in target.children if isinstance(x, Node))
                    if target.tag == "li":
                        real = [x for x in target.children if not (isinstance(x, str) and not x.strip())]
                        if real and isinstance(real[0], Node) and real[0].tag == "p":
                            target = real[0]
                    target.children[:0] = pending
                    pending = []
            out.append(child)
        if pending:
            raise PageSplitError("頁標落喺表格或者列表收尾之後，切唔到。")
        node.children = out

    go(root)
    return numbers


def _relocate(text: str) -> str:
    """Move sentinels from inside a row, cell or item opening to just before it, and past ``|}``."""
    cell = r"[|!] (?:(?:rowspan|colspan|style|scope)=[^|\n]*\| )?"
    text = re.sub(r"(?m)^(\|-\n" + cell + r")((?:" + _SENT + r")+)", r"\2\1", text)
    text = re.sub(r"(?m)^(" + cell + r")((?:" + _SENT + r")+)(?=[^\s" + _SENT[1:-1] + r"])", r"\2\1", text)
    text = re.sub(r"(?m)^((?:[*#]+ )|<li>(?:<p>)?)((?:" + _SENT + r")+)", r"\2\1", text)
    return re.sub(r"((?:" + _SENT + r")+)(\n\|\})(?=\n|$)", r"\2\1", text)


def _title_lines(text: str) -> str:
    """Style guide: no level-1 headings. Book titles on covers become centred text."""
    return re.sub(r"(?m)(?:^|(?<=" + _SENT + r"))= (.+) =(?=" + _SENT + r"|$)", r"{{center|{{x-larger|\1}}}}", text)


def _walk_open(text: str, stack: list[str]) -> list[str]:
    stack = list(stack)
    for token in _TOKEN.findall(text):
        if token.startswith("{|"):
            stack.append(token)
        elif token == "|}":
            while stack and not stack[-1].startswith("{|"):
                stack.pop()
            if not stack:
                raise PageSplitError("表格開閂唔對稱。")
            stack.pop()
        elif token.startswith("</"):
            if not stack or not re.match("<" + token[2:-1].strip() + r"\b", stack[-1]):
                raise PageSplitError(f"標籤開閂唔對稱：{token}")
            stack.pop()
        else:
            stack.append(token)
    return stack


def _closers(stack: list[str]) -> str:
    out = ""
    for opener in reversed(stack):
        out += "\n|}" if opener.startswith("{|") else "</" + re.match(r"<(\w+)", opener)[1] + ">"
    return (NOPT + out) if out.startswith("\n") else out


def _openers(stack: list[str], inside: str | None) -> str:
    out = ""
    for opener in stack:
        out += ("\n" if out else "") + opener if opener.startswith("{|") else opener
    if inside in ("cell", "incell"):
        out += "\n|-" + ("\n| " if inside == "incell" else "")
    return out


def reorder(body: str, order: list[int], joins: dict[str, str]) -> str:
    """Put a book bound from both ends into reading order. ``joins`` lists pages continuing a sentence."""
    marks = list(MARK.finditer(body))
    if [m[1] for m in marks] != [str(n) for n in range(1, len(marks) + 1)] or sorted(order) != list(range(1, len(marks) + 1)):
        raise PageSplitError("閱讀次序同頁標唔相符。")
    text = {int(m[1]): body[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(body)] for i, m in enumerate(marks)}
    out, last = "", None
    if set(joins) - {str(n) for n in order}:
        raise PageSplitError("接頁資料有唔存在嘅張次。")
    for n in order:
        chunk = text[n]
        if str(n) in joins:
            if last is None or n == last + 1:
                raise PageSplitError(f"第 {n} 張冇換次序，唔應該有接頁資料。")
            if joins[str(n)] not in ("", " ") or not chunk.strip():
                raise PageSplitError(f"第 {n} 張嘅接頁資料有誤。")
            chunk = joins[str(n)] + chunk.lstrip()
            out = out.rstrip()
        elif last is not None and n != last + 1 and chunk.strip() and not chunk.startswith("\n"):
            raise PageSplitError(f"第 {n} 張換咗次序，但未講明點樣接上一張。")
        out += f"<!-- scan {n} -->" + chunk
        last = n
    return out


def split_book(body: str, image_map: dict, *, drop_images=(), keep_h1: bool = False, order: list[int] | None = None) -> dict:
    """Return per-page parts, in reading order, plus the uncut wikitext; raises when the cut would alter content."""
    if not MARK.search(body):
        raise PageSplitError("正文冇頁標。")
    if MARK.sub("", body[: MARK.search(body).start()]).strip():
        raise PageSplitError("第一個頁標之前有正文。")
    if "unknown" in MARK.findall(body):
        raise PageSplitError("有未定位區段，要先補頁標。")
    expanded, footnotes = W._expand_footnotes(_attach(body))
    protected, spaces = W._protect_spaces(expanded)
    html = W._restore_spaces(W._markdown().render(protected), spaces)
    parser = _DOM(True)
    parser.feed(html)
    root = parser.finish()
    dropped: list[str] = []
    _drop_images(root, set(drop_images), dropped)
    missing = set(drop_images) - set(dropped)
    if missing:
        raise PageSplitError(f"要刪嘅書影喺正文搵唔到：{sorted(missing)[:3]}")
    _hoist(root)
    numbers = _plant(root)
    order = order or list(range(1, len(numbers) + 1))
    if [int(n) for n in numbers] != order:
        raise PageSplitError("頁標唔連續。")
    converter = W._Converter(image_map, footnotes=footnotes)
    marked = _relocate(converter.blocks(root.children).rstrip() + "\n")
    level_one = len(re.findall(r"(?m)^(?:" + _SENT + r")*= .+ =(?:" + _SENT + r")*$", marked))
    if not keep_h1:
        marked = _title_lines(marked)
    if re.findall(_SENT, marked) != [chr(0xF0001 + i) for i in range(len(numbers))]:
        raise PageSplitError("頁標次序喺轉換後有變。")
    raw = re.split(_SENT, marked)
    if raw[0].strip():
        raise PageSplitError("第一頁之前有內容。")
    pages = _assemble(raw[1:])
    for page, n in zip(pages, order):
        page["scan"] = n
    starts, at = {}, len(raw[0])
    for page, text in zip(pages, raw[1:]):
        starts[page["scan"]] = at
        at += len(text)
    whole = re.sub(_SENT, "", marked)
    if _squash(rejoin(pages)) != _squash(whole):
        raise PageSplitError("各頁拼返同全本唔一致。")
    return {"pages": pages, "wikitext": whole, "images": converter.images, "dropped_images": dropped, "level_one": level_one, "starts": starts}


def _assemble(raw: list[str]) -> list[dict]:
    pages = [dict(scan=i + 1, header="", lead="", body=text.strip(" \t\r\n"), tail="", footer="", join="", manual=[])
             for i, text in enumerate(raw)]
    stack: list[str] = []
    previous = None
    for i, page in enumerate(pages):
        if not page["body"]:
            continue
        right = page["body"]
        if previous is None:
            if right[0] in "=*#:;" or right.startswith("{|"):
                page["lead"] = "\n"
            page["join"] = "start"
        else:
            left = pages[previous]
            gap = raw[previous][len(raw[previous].rstrip(" \t\r\n")):] + "".join(raw[previous + 1:i]) + raw[i][:len(raw[i]) - len(raw[i].lstrip(" \t\r\n"))]
            _join(left, page, gap, stack)
            if page["join"] == "row" and _rowspan_crosses("".join(p["body"] + "\n" for p in pages[:i])):
                page["manual"].append("合併格跨頁")
        stack = _walk_open(right, stack)
        previous = i
    if stack:
        raise PageSplitError("書末仲有未閂嘅表格或者標籤。")
    return pages


def _rowspan_crosses(before: str) -> bool:
    """True when a rowspan opened on an earlier page still covers the next row."""
    rows = before[before.rfind("{|"):].split("\n|-")[1:]
    return any(i + int(n) > len(rows) for i, row in enumerate(rows) for n in re.findall(r'rowspan="(\d+)"', row))


def _join(left: dict, right: dict, gap: str, stack: list[str]) -> None:
    lines, text = gap.count("\n"), right["body"]
    last_line = left["body"].rsplit("\n", 1)[-1]
    heading_end = bool(_HEADING.fullmatch(last_line))
    in_table = any(x.startswith("{|") for x in stack)
    inside = None
    if in_table and stack[-1].startswith("{|"):
        if lines and text.startswith("|-"):
            right["join"], right["lead"] = "row", NOPT + "\n"
        elif lines and text[0] in "|!":
            right["join"], right["lead"], inside = "cell", NOPT + "\n", "cell"
        else:
            right["join"], inside = "incell", "incell"
            right["manual"].append("表格格內斷開")
    elif in_table:
        right["join"], inside = "incell", "incell"
        right["manual"].append("表格格內斷開")
    elif lines == 0:
        right["join"] = "inline"
        if gap:
            right["join"] = "space"
            left["tail"] += "&#32;"
            right["manual"].append("接頁有空格")
    elif lines == 1:
        right["join"], right["lead"] = "item", "\n"
    else:
        right["join"] = "block"
        both_lists = last_line[:1] in tuple("*#:;") and text[0] in "*#:;"
        if text.startswith("{|") or text[0] in "=*#:;":
            right["lead"] = "\n"
            if heading_end or both_lists:
                left["tail"] += "\n\n" + NOP
        elif _BLOCK_START.match(text):
            right["lead"] = "\n\n"
            if heading_end:
                left["tail"] += "\n\n" + NOP
        else:
            left["tail"] += "\n\n" + NOP
    if stack:
        left["footer"] = _closers(stack)
        right["header"] = _openers(stack, inside)


def _visible(text: str) -> str:
    """Letters and figures of a wikitext block, enough to recognise where it begins."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)|\[\[File:[^\]]*\]\]|<[^>]+>|\{\{center\||\{\{x-larger\|", "", text)
    text = re.sub(r'(?m)^\{\|[^\n]*|(?:rowspan|colspan)="\d+"|style="[^"]*"', "", text)
    return re.sub(r"&#\d+;|[\W_]+", "", text)


def _corrected_opening(text: str, opening: str) -> list[int]:
    """The one paragraph that begins almost like ``opening``, for a book proofread since it was published."""
    opening, found = opening[:40], {}
    if len(opening) < 8:
        return []
    for m in re.finditer(r"\n{2,}", text):
        rest = _visible(text[m.end():])
        size = min(len(opening), len(rest))
        # Corrections replace a character here and there, so most of the first eight stay in place.
        if size >= 8 and sum(a == b for a, b in zip(opening[:8], rest)) >= 5:
            if SequenceMatcher(None, opening[:size], rest[:size], autojunk=False).ratio() >= 0.75:
                found[len(rest)] = m.end()  # breaks around an empty block count once, at the last
    return list(found.values())


def partition(result: dict, parts: list[dict]) -> list[str]:
    """Cut the whole text where each published subpage begins and mark mid-page starts with sections.

    ``parts`` lists ``name``, ``scan``, ``inside`` and ``opening`` in reading order. Pages holding two
    parts get ``pieces``: the text each part transcludes from that page.
    """
    whole, pages = result["wikitext"], {p["scan"]: p for p in result["pages"]}
    cuts = []
    for i, part in enumerate(parts):
        begin = result["starts"][part["scan"]]
        if i == 0:
            cuts.append(0)
            continue
        if part["inside"]:
            following = [s for s in result["starts"].values() if s > begin]
            text = whole[begin : min(following, default=len(whole))]
            opening = _visible(part["opening"])[:16]
            spots = []
            for m in re.finditer(r"\n{2,}", text):
                rest = _visible(text[m.end():])[: len(opening)]
                if rest == opening or (len(rest) >= 4 and opening.startswith(rest)):
                    if spots and not _visible(text[spots[-1] : m.end()]):
                        spots.pop()
                    spots.append(m.end())
            if not spots:
                spots = _corrected_opening(text, _visible(part["opening"]))
            if not opening or len(spots) != 1:
                raise PageSplitError(f"第 {part['scan']} 張搵唔到「{part['name']}」由邊度開始。")
            begin += spots[0]
        cuts.append(begin)
    if cuts != sorted(cuts) or len(set(cuts)) != len(cuts):
        raise PageSplitError("分頁次序有誤。")
    texts = [re.sub(r"\n{3,}", "\n\n", whole[a:b]).strip("\n") + "\n" for a, b in zip(cuts, cuts[1:] + [len(whole)])]
    if _squash("".join(texts)) != _squash(whole):
        raise PageSplitError("各分頁拼返同全本唔一致。")
    for scan in {p["scan"] for p in parts[1:] if p["inside"]}:
        page = pages[scan]
        begin = result["starts"][scan]
        raw_end = min((s for s in result["starts"].values() if s > begin), default=len(whole))
        here = [i for i, c in enumerate(cuts) if i and parts[i]["scan"] == scan and parts[i]["inside"]]
        if any(parts[i]["scan"] == scan and not parts[i]["inside"] for i in range(1, len(parts))):
            here.insert(0, next(i for i in range(1, len(parts)) if parts[i]["scan"] == scan and not parts[i]["inside"]))
            edges, names = [begin] + [cuts[i] for i in here[1:]] + [raw_end], [parts[i]["name"] for i in here]
        else:
            edges, names = [begin] + [cuts[i] for i in here] + [raw_end], [parts[here[0] - 1]["name"]] + [parts[i]["name"] for i in here]
        if page["header"] or page["footer"]:
            raise PageSplitError(f"第 {scan} 張有跨頁表格，分章位要人手處理。")
        pieces = {}
        for k, name in enumerate(names):
            chunk = whole[edges[k] : edges[k + 1]].strip(" \t\r\n")
            lead = page["lead"] if k == 0 else ("\n" if chunk[:1] in tuple("=*#:;") or chunk.startswith("{|") else "")
            pieces[name] = lead + chunk + (page["tail"] if k == len(names) - 1 else "")
        page["pieces"] = pieces
        page["body"] = "\n\n".join(f'<section begin="{n}" />{t}<section end="{n}" />' for n, t in pieces.items())
        page["lead"] = page["tail"] = ""
    return texts


def finish(pages: list[dict]) -> None:
    """A heading closing the transcluded range also needs a separator after it."""
    filled = [p for p in pages if p["body"]]
    if filled and _HEADING.fullmatch(filled[-1]["body"].rsplit("\n", 1)[-1]) and NOP not in filled[-1]["tail"]:
        filled[-1]["tail"] += "\n\n" + NOP


def rejoin(pages: list[dict]) -> str:
    """Rebuild the uncut text from the pages, removing only boundary helpers."""
    out = ""
    for page in pages:
        out += page["lead"].replace(NOPT, "") + page["body"] + page["tail"].replace(NOP, "").replace("&#32;", " ")
    return out


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)
