"""What the main page of a transcribed book must look like; checked before every write."""
from __future__ import annotations

import re

RULES = {
    "pages_tag": "用咗 <pages>：內文標題唔會登記做章節，左邊欄目錄會係空。改用逐張 {{Page:…}} 直接嵌入。",
    "green_toc": "用咗 {{Auxiliary Table of Contents}} 章節框：讀者要嘅係左邊欄跟住捲動嘅目錄，唔好用框頂替。",
    "no_scan": "開頭冇連去原 PDF 嘅縮圖：加 [[File:原檔.pdf|thumb|書名原文掃描]]。淨係文字寫底本唔夠。",
    "bare_index": "頁首直接顯示 Index: 檔名：改做「底本見[[:File:X|原書掃描]]，逐頁校對見[[Index:X|索引頁]]」。",
    "pasted_text": "主頁冇嵌入 Page:：全書文字唔可以直接貼入主頁。",
    "no_robot": "欠 {{robot made}}。",
    "sidebar": "左邊欄目錄同正文標題數目唔一致。",
}


def layout_problems(text: str, sections: int | None = None, headings: int | None = None) -> list[str]:
    """Return the names of the broken rules. ``sections`` is what the parser put in the sidebar contents."""
    body = re.sub(r"(?s)<!--.*?-->", "", text)
    embedded = re.search(r"\{\{\s*(?:Page|#section(?:-h|-x)?\s*:\s*Page)\s*:|\{\{\s*transclude pages\s*\|", body, re.I)
    checks = {
        "pages_tag": re.search(r"<pages\b", body, re.I),
        "green_toc": re.search(r"\{\{\s*(?:Auxiliary Table of Contents|AuxTOC)\b", body, re.I),
        "no_scan": not re.search(r"\[\[\s*(?:File|Image|檔案|文件)\s*:[^\[\]]*\|[^\[\]]*(?:thumb|frameless|\d+px)", body[:embedded.start()] if embedded else body, re.I),
        "bare_index": re.search(r"\[\[\s*:?\s*Index\s*:[^\[\]|]+\]\]", body, re.I),
        "pasted_text": not embedded and not re.search(r"<pages\b", body, re.I),
        "no_robot": not re.search(r"\{\{\s*robot made\b", body, re.I),
        "sidebar": sections is not None and sections != headings,
    }
    return [name for name, broken in checks.items() if broken]


def explain(names: list[str]) -> str:
    return "\n".join(f"- {RULES[name]}" for name in names)
