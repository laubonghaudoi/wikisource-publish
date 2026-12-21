"""Cut one converted book into ProofreadPage bodies at its ``<!-- scan N -->`` markers.

The book is converted once, with every marker carried through as a sentinel, and the
wikitext is cut afterwards. Converting page by page loses table rows and list levels.
Boundary markup follows zh.wikisource behaviour: ``<pages>`` joins pages with no
separator, strips trailing whitespace and puts a page-number span before each page.
"""
from __future__ import annotations

import re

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


def split_book(body: str, image_map: dict, *, drop_images=(), keep_h1: bool = False) -> dict:
    """Return per-page parts plus the uncut wikitext; raises when the cut would alter content."""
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
    if [int(n) for n in numbers] != list(range(1, len(numbers) + 1)):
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
    whole = re.sub(_SENT, "", marked)
    if _squash(rejoin(pages)) != _squash(whole):
        raise PageSplitError("各頁拼返同全本唔一致。")
    return {"pages": pages, "wikitext": whole, "images": converter.images, "dropped_images": dropped, "level_one": level_one}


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
