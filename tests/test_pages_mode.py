import contextlib
import io
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from publisher import pages_workflow as flow  # noqa: E402
from publisher.models import PublicationError, digest, json_write  # noqa: E402
from publisher.page_site import (crop, differences, embed, headings, images, index_text, labels, marker, pagelist, page_text,  # noqa: E402
                                 parse_page, rebuild_main, same_page, simulate)
from publisher.page_split import PageSplitError, finish, partition, reorder, split_book  # noqa: E402


def shown(*args):
    """embed() without the wrapper, page numbers and line breaks."""
    text = embed(*args)
    return re.sub(r"<span>.*?</span>|<!--\n-->", "", text)[len('<div class="prp-pages-output" lang="zh-Hant">\n'):-len("\n</div>")]


def cut(body, images=None, **kw):
    pages = split_book(body, images or {}, **kw)["pages"]
    finish(pages)
    return pages


class SplitTests(unittest.TestCase):
    def test_paragraph_continues_without_helpers(self):
        a, b = cut("<!-- scan 1 -->\n甲乙<!-- scan 2 -->丙丁\n")
        self.assertEqual((a["body"], a["tail"], b["lead"], b["body"]), ("甲乙", "", "", "丙丁"))

    def test_new_paragraph_gets_nop_on_previous_page(self):
        a, b = cut("<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\n乙。\n")
        self.assertEqual((a["tail"], b["lead"], b["body"]), ("\n\n{{nop}}", "", "乙。"))

    def test_heading_at_top_and_bottom(self):
        a, b, c = cut("<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\n## 題<!-- scan 3 -->\n\n乙。\n")
        self.assertEqual((b["lead"], b["body"], b["tail"]), ("\n", "== 題 ==", "\n\n{{nop}}"))
        self.assertEqual((a["tail"], c["lead"]), ("", ""))

    def test_marker_before_closing_hashes_does_not_break_heading(self):
        a, b = cut("<!-- scan 1 -->\n## 南天祥摺<!-- scan 2 --> ##\n\n乙。\n")
        self.assertEqual(a["body"], "== 南天祥摺 ==")
        self.assertEqual(b["body"], "乙。")

    def test_heading_closing_the_book_is_separated(self):
        self.assertEqual(cut("<!-- scan 1 -->\n甲。\n\n## 完\n")[0]["tail"], "\n\n{{nop}}")

    def test_blank_page_between_paragraphs(self):
        a, b, c = cut("<!-- scan 1 -->\n甲。<!-- scan 2 --><!-- scan 3 -->\n\n乙。\n")
        self.assertEqual((a["tail"], b["body"], b["tail"], c["body"]), ("\n\n{{nop}}", "", "", "乙。"))

    def test_table_between_rows_reopens_in_noinclude_fields(self):
        a, b = cut("<!-- scan 1 -->\n| 名 | 址 |\n| --- | --- |\n| 甲 | 一 |\n| <!-- scan 2 -->乙 | 二 |\n")
        self.assertTrue(a["body"].endswith("| 甲\n| 一"))
        self.assertEqual(a["footer"], "{{nopt}}\n|}")
        self.assertEqual((b["header"], b["lead"]), ('{| class="wikitable"', "{{nopt}}\n"))
        self.assertEqual(b["body"], "|-\n| 乙\n| 二\n|}")

    def test_marker_after_last_cell_keeps_table_end_on_first_page(self):
        a, b = cut("<!-- scan 1 -->\n| 名 |\n| --- |\n| 甲<!-- scan 2 --> |\n\n尾。\n")
        self.assertTrue(a["body"].endswith("|}"))
        self.assertEqual((a["footer"], b["header"], b["body"]), ("", "", "尾。"))

    def test_cell_and_rowspan_breaks_are_flagged_for_a_person(self):
        _, b = cut("<!-- scan 1 -->\n<table><tr><td>甲<!-- scan 2 -->乙</td></tr></table>\n")
        self.assertEqual((b["join"], b["manual"]), ("incell", ["表格格內斷開"]))
        _, b = cut('<!-- scan 1 -->\n<table><tr><td rowspan="2">甲</td><td>一</td></tr><!-- scan 2 --><tr><td>二</td></tr></table>\n')
        self.assertEqual(b["manual"], ["合併格跨頁"])

    def test_list_items_keep_level(self):
        a, b = cut("<!-- scan 1 -->\n- 甲\n  - 子<!-- scan 2 -->\n  - 丑\n- 乙\n")
        self.assertEqual((a["body"], b["lead"], b["body"]), ("* 甲\n** 子", "\n", "** 丑\n* 乙"))

    def test_open_inline_tag_is_closed_and_reopened(self):
        a, b = cut("<!-- scan 1 -->\n**甲<!-- scan 2 -->乙**\n")
        self.assertEqual((a["footer"], b["header"]), ("</strong>", "<strong>"))

    def test_foreign_space_is_kept_and_flagged(self):
        a, b = cut("<!-- scan 1 -->\nSun <!-- scan 2 -->Yat-sen\n")
        self.assertEqual((a["tail"], b["manual"]), ("&#32;", ["接頁有空格"]))

    def test_book_title_is_centred_not_level_one(self):
        self.assertEqual(cut("<!-- scan 1 -->\n# 書名\n")[0]["body"], "{{center|{{x-larger|書名}}}}")

    def test_dropped_facsimile_leaves_heading_separated(self):
        a, b = cut("<!-- scan 1 -->\n## 題\n\n![原頁](images/1.jpg)<!-- scan 2 -->\n\n乙。\n",
                   {"images/1.jpg": {"filename": "書.pdf", "page": 1}}, drop_images=["images/1.jpg"])
        self.assertEqual((a["body"], a["tail"]), ("== 題 ==", "\n\n{{nop}}"))

    def test_refuses_unlocated_or_unordered_markers(self):
        for body in ("甲\n", "甲<!-- scan 1 -->乙\n", "<!-- scan 1 -->\n甲<!-- scan unknown -->乙\n", "<!-- scan 1 -->\n甲<!-- scan 3 -->乙\n"):
            with self.assertRaises(PageSplitError):
                split_book(body, {})


class PartitionTests(unittest.TestCase):
    parts = [dict(name="卷首", scan=1, inside=False, opening=""), dict(name="下", scan=2, inside=True, opening="第二章丙")]

    def test_mid_page_subpage_uses_sections(self):
        result = split_book("<!-- scan 1 -->\n甲。\n\n乙<!-- scan 2 -->續。\n\n## 第二章\n\n丙。<!-- scan 3 -->\n\n丁。\n", {})
        texts = partition(result, self.parts)
        self.assertEqual(texts, ["甲。\n\n乙續。\n", "== 第二章 ==\n\n丙。\n\n丁。\n"])
        page = result["pages"][1]
        self.assertEqual(page["body"], '<section begin="卷首" />續。<section end="卷首" />\n\n<section begin="下" />\n== 第二章 ==\n\n丙。\n\n{{nop}}<section end="下" />')
        first = simulate(result["pages"][:2], "書.pdf", [1, 2], "", "卷首")
        second = simulate(result["pages"][1:], "書.pdf", [2, 3], "下", "")
        self.assertNotIn("第二章", first)
        self.assertNotIn("續。", second)
        self.assertIn("</span>\n== 第二章 ==", second)
        self.assertEqual(shown("書.pdf", [1, 2], (), "", "卷首"), "{{Page:書.pdf/1}}{{#section:Page:書.pdf/2|卷首}}")
        self.assertEqual(shown("書.pdf", [2, 3], (), "下", ""), "{{#section:Page:書.pdf/2|下}}{{Page:書.pdf/3}}")
        self.assertEqual(shown("書.pdf", [2], (), "下", "下"), "{{#section:Page:書.pdf/2|下}}")
        with self.assertRaises(PublicationError):
            embed("書.pdf", [2], (), "上", "下")

    def test_page_start_needs_no_section(self):
        result = split_book("<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\n## 第二章\n\n丙。\n", {})
        texts = partition(result, [self.parts[0], dict(self.parts[1], inside=False)])
        self.assertEqual(texts, ["甲。\n", "== 第二章 ==\n\n丙。\n"])
        self.assertNotIn("section", result["pages"][1]["body"])

    def test_corrected_opening_is_still_found(self):
        body = "<!-- scan 1 -->\n甲。<!-- scan 2 -->乙。\n\n## 敎育文化類\n\n### 壹、國民敎育\n\n一、發展國民敎育之辦法。\n\n末段另外一句說話，同開頭冇相干。\n"
        part = dict(self.parts[1], opening="##教育文化類###壹、國民教育一、發展國民教育之辦法。")
        texts = partition(split_book(body, {}), [self.parts[0], part])
        self.assertTrue(texts[1].startswith("== 敎育文化類 =="))
        self.assertTrue(texts[0].endswith("乙。\n"))

    def test_corrected_opening_with_two_likely_starts_is_refused(self):
        body = "<!-- scan 1 -->\n甲。<!-- scan 2 -->乙。\n\n第一次會議決議案執行情形如下。\n\n第二次會議決議案執行情形如下。\n"
        with self.assertRaises(PageSplitError):
            partition(split_book(body, {}), [self.parts[0], dict(self.parts[1], opening="第三次會議決議案執行情形如下。")])

    def test_unclear_start_is_refused(self):
        body = "<!-- scan 1 -->\n甲。<!-- scan 2 -->乙。\n\n丙丙。\n\n丙丙。\n"
        with self.assertRaises(PageSplitError):
            partition(split_book(body, {}), [self.parts[0], dict(self.parts[1], opening="丙丙")])


class ReversedTests(unittest.TestCase):
    def test_book_bound_from_both_ends(self):
        body = "<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\ntwo ends.<!-- scan 3 -->\n\nEnglish one"
        order = [1, 3, 2]
        result = split_book(reorder(body, order, {"2": " "}), {}, order=order)
        self.assertEqual([p["scan"] for p in result["pages"]], order)
        self.assertEqual([p["join"] for p in result["pages"]], ["start", "block", "space"])
        self.assertEqual(result["pages"][1]["body"] + result["pages"][1]["tail"], "English one&#32;")
        self.assertEqual(shown("書.pdf", order), "{{Page:書.pdf/1}}{{Page:書.pdf/3}}{{Page:書.pdf/2}}")
        text = simulate(result["pages"], "書.pdf", order)
        self.assertIn("English one&#32;" + marker("書.pdf", 2, 2) + "two ends.", text)
        body = "<!-- scan 1 -->\n甲<!-- scan 2 -->乙。<!-- scan 3 -->\n\ntwo<!-- scan 4 -->\n\none"
        pages = split_book(reorder(body, [1, 2, 4, 3], {}), {}, order=[1, 2, 4, 3])["pages"]
        self.assertEqual([p["join"] for p in pages], ["start", "inline", "block", "block"])
        with self.assertRaises(PageSplitError):
            reorder(body, [1, 3, 2, 4], {})
        body = body.replace("two<!-- scan 4 -->\n\none", "two<!-- scan 4 -->one")
        with self.assertRaises(PageSplitError):
            reorder(body, [1, 2, 4, 3], {})
        body = "<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\ntwo ends.<!-- scan 3 -->\n\nEnglish one"
        for joins in ({"2": " "}, {"9": ""}, {"1": ""}):
            with self.assertRaises(PageSplitError):
                reorder(body, [1, 3, 2] if joins != {"2": " "} else [1, 2, 3], joins)
        for bad in ([1, 2], [1, 2, 2]):
            with self.assertRaises(PageSplitError):
                reorder(body, bad, {})


class SiteTests(unittest.TestCase):
    page = dict(scan=1, header="", lead="", body="甲", tail="", footer="")

    def test_page_text_round_trip_and_level_limit(self):
        text = page_text(self.page, "某用戶")
        self.assertEqual(parse_page(text), dict(level=1, user="某用戶", header="", body="甲", footer=""))
        self.assertEqual(parse_page(page_text(dict(self.page, body=""), "某用戶"))["level"], 0)
        self.assertTrue(same_page(text, text.replace("某用戶", "他人")))
        self.assertFalse(same_page(text, text.replace("甲", "乙")))
        with self.assertRaises(PublicationError):
            page_text(self.page, "account@upload")

    def test_long_books_and_duplicate_scans(self):
        self.assertEqual(shown("書.pdf", [1, 2, 3], [2]), "{{Page:書.pdf/1}}{{Page:書.pdf/3}}")
        self.assertEqual(shown("書.pdf", range(1, 1203)).count("{{Page:"), 1202)
        self.assertEqual(embed("書.pdf", [2], [2]), "")
        hidden = dict(self.page, body="重出", excluded=True)
        self.assertNotIn("重出", simulate([self.page, hidden], "書.pdf", [1, 2]))

    def test_page_numbers_follow_the_index(self):
        listed = '<pagelist 1to3="–" 4=1 6="附" 9=20 />'
        self.assertEqual(labels(listed, [1, 3, 4, 5, 6, 7, 9, 10]), {1: "–", 3: "–", 4: "1", 5: "2", 6: "附", 7: "4", 9: "20", 10: "21"})
        self.assertEqual(labels("<pagelist />", [1, 7]), {1: "1", 7: "7"})
        text = embed("書.pdf", [1, 2, 3], (), "", "", {1: "–", 3: "1"}, {2})
        self.assertEqual(text, '<div class="prp-pages-output" lang="zh-Hant">\n' + marker("書.pdf", 1, "–") + "{{Page:書.pdf/1}}<!--\n-->{{Page:書.pdf/2}}<!--\n-->"
                         + marker("書.pdf", 3, "1") + "{{Page:書.pdf/3}}\n</div>")
        self.assertNotIn("pagenum", simulate([dict(self.page, body="")], "書.pdf", [1]))

    def test_a_paragraph_may_cross_scans_that_are_not_neighbours(self):
        pages = cut("<!-- scan 1 -->\n甲乙<!-- scan 2 -->丙丁<!-- scan 3 -->\n\n戊\n")
        self.assertIn("甲乙" + marker("書.pdf", 5, 5) + "丙丁", simulate(pages, "書.pdf", [1, 5, 3]))

    def test_crop_box(self):
        text = crop("書.pdf", 5, [100, 50, 300, 250], [500, 700], "某|照", 400, 900)
        for line in ("|bSize = 900", "|cWidth = 360", "|oTop = 90", "|oLeft = 180", "|Page = 5", "|Alt = 某 照"):
            self.assertIn(line + "\n", text)
        self.assertEqual(images(text), [("書.pdf", 5, "某 照")])
        self.assertEqual(images(text + "\n\n" + text), [("書.pdf", 5, "某 照")])
        pages = [dict(body="甲\n\n[[File:書.pdf|page=5|frameless|800px|alt=某照]]\n\n乙")]
        choice = {"i.jpg": {"裁": [[0, 0, 100, 100], [200, 0, 300, 100]], "圖": [500, 700], "闊": [100, 120]}}
        flow._crop_images(pages, [], choice, {"i.jpg": dict(filename="書.pdf", page=5)}, 900)
        self.assertEqual(pages[0]["body"].count("CSS image crop"), 2)
        pages = [dict(body="甲\n\n[[File:書.pdf|page=5|frameless|800px|alt=某照]]\n\n乙")]
        choice["i.jpg"]["闊"] = [600, 600]
        flow._crop_images(pages, [], choice, {"i.jpg": dict(filename="書.pdf", page=5)}, 9000)
        self.assertEqual(pages[0]["body"].count("overflow-x:auto"), 2)
        self.assertEqual(images(pages[0]["body"]), [("書.pdf", 5, "某照")])

    def test_picture_goes_to_its_own_page_without_cutting_a_sentence(self):
        row = {"說明": "相"}

        def put(body, n, **kw):
            images = {f"加圖:{n}": dict(filename="書.pdf", page=int(n))}
            order = kw.get("order")
            arrange = (lambda x: reorder(x, order, kw["joins"])) if order else (lambda x: x)
            result = flow._place_images(body, {n: row}, lambda x: split_book(arrange(x), images, order=order))
            return {p["scan"]: p["body"] for p in result["pages"]}
        body = "<!-- scan 1 -->\n\n甲。\n\n乙半句<!-- scan 2 -->下半句。\n\n丙。\n\n<!-- scan 3 -->\n\n丁半句<!-- scan 4 -->完。\n\n戊半<!-- scan 5 -->句。\n"
        self.assertTrue(put(body, "1")[1].startswith("[[File:書.pdf|page=1|"))
        self.assertTrue(put(body, "2")[2].endswith("alt=相]]"))
        self.assertRegex(put(body, "4")[4], r"^完。\n\n\[\[File:[^\]]*\]\]\n\n戊半$")
        self.assertRegex(put(body, "5")[5], r"^句。\n\n\[\[File:")
        items = "<!-- scan 1 -->\n\n文。\n\n- 甲\n- 乙\n<!-- scan 2 -->\n- 丙\n- 丁\n\n尾。\n"
        self.assertRegex(put(items, "2")[2], r"^\* 丙\n\* 丁\n\n(?:尾。\n\n)?\[\[File:")
        table = "<!-- scan 1 -->\n\n| 名 | 數 |\n|---|---|\n| 甲 | 一 |\n<!-- scan 2 -->\n| 乙 | 二 |\n\n尾。\n"
        pages = put(table, "2")
        self.assertNotIn("&#124;", pages[2])
        self.assertIn("| 乙\n| 二", pages[2])
        turned = "<!-- scan 1 -->\n\n中文。\n\n<!-- scan 2 -->\n\nlast words.\n\n<!-- scan 3 -->\n\nfirst\n"
        pages = put(turned, "2", order=[1, 3, 2], joins={"2": " "})
        self.assertRegex(pages[2], r"^last words\.\n\n\[\[File:")
        for bad, n in (("<!-- scan 1 -->\n\n甲<!-- scan 2 -->乙<!-- scan 3 -->丙", "2"), (body, "9")):
            with self.assertRaises(PublicationError):
                put(bad, n)
        for text in ("", "甲]]"):
            row["說明"] = text
            with self.assertRaises(PublicationError):
                put(body, "1")

    def test_crop_box_outside_the_scan_is_refused(self):
        with self.assertRaises(PublicationError):
            crop("書.pdf", 5, [300, 50, 100, 250], [500, 700], "", 400, 900)

    def test_reordered_source_pages(self):
        self.assertEqual(shown("書.pdf", [1, 3, 2]), "{{Page:書.pdf/1}}{{Page:書.pdf/3}}{{Page:書.pdf/2}}")

    def test_pagelist_follows_source_order(self):
        folio = {"pages": {"2": {"folio": 1}, "3": {"folio": 2}, "4": {"folio": None}}}
        self.assertEqual(pagelist(4, folio, [1, 2, 3, 4]), '<pagelist 1="–" 2=1 4="–" />')
        self.assertEqual(pagelist(4, folio, [1, 3, 4, 2]), '<pagelist 1to2="–" 3=1 />')
        self.assertEqual(pagelist(4, None, [1, 2, 3, 4]), "<pagelist />")

    def test_index_rejects_unknown_field(self):
        self.assertIn("|Progress=C\n", index_text({"Title": "[[書]]"}, "<pagelist />"))
        with self.assertRaises(PublicationError):
            index_text({"Bad": "x"}, "")

    def test_repeated_headings_get_suffix(self):
        self.assertEqual([h[1] for h in headings("== 甲 ==\n\n=== 乙 ===\n\n== 甲 ==\n")], ["甲", "乙", "甲_2"])
        self.assertEqual([h[1] for h in headings("== 一　總則 ==\n\n== 一 總則 ==\n")], ["一　總則", "一 總則_2"])

    live = ("{{header\n | title = 書\n | notes = 見{{tl|x}}。\n}}\n\n[[File:書.pdf|thumb|書原文掃描]]\n\n甲。\n\n== 題 ==\n\n乙。\n\n"
            "[[File:書.pdf|page=2|frameless|480px|alt=第2張原圖|第2張原圖]]\n\n本文\n{{PD-old}}\n\n[[Category:書]]")
    whole = "{{center|{{x-larger|書}}}}\n\n甲。\n\n== 題 ==\n\n乙。\n"

    def test_main_page_keeps_everything_but_the_text(self):
        result = rebuild_main(self.live, self.whole, "書.pdf", [1, 2], "書")
        self.assertEqual(result["differences"], [])
        self.assertTrue(result["robot_added"])
        self.assertIn('}}\n{{robot made}}\n\n[[File:書.pdf|thumb|書原文掃描]]\n\n本書文字嵌入自[[Index:書.pdf|逐頁校對頁]]，歡迎對照掃描修訂。\n\n<div class="prp-pages-output" lang="zh-Hant">\n<span>', result["text"])
        self.assertIn("{{Page:書.pdf/2}}\n</div>\n\n本文\n{{PD-old}}", result["text"])
        self.assertNotIn("Auxiliary Table of Contents", result["text"])
        self.assertTrue(result["text"].endswith("本文\n{{PD-old}}\n\n[[Category:書]]"))
        self.assertNotIn("甲。", result["text"])
        again = rebuild_main(self.live.replace("}}\n\n[[File", "}}\n{{Robot made}}\n\n[[File", 1), self.whole, "書.pdf", [1, 2], "書")
        self.assertFalse(again["robot_added"])

    def test_a_root_page_without_a_scan_box_gets_one(self):
        box = "[[File:書.pdf|thumb|書原文掃描]]"
        bare = self.live.replace(box + "\n\n", "")
        result = rebuild_main(bare, self.whole, "書.pdf", [1, 2], "書")
        self.assertEqual(result["differences"], [])
        self.assertEqual(result["text"], rebuild_main(self.live, self.whole, "書.pdf", [1, 2], "書")["text"])
        self.assertEqual(result["text"].count(box), 1)
        self.assertNotIn(box, rebuild_main(bare, self.whole, "書.pdf", [1, 2], "書/下篇")["text"])
        cover = self.live.replace(box, "[[File:書.pdf|page=1|frameless|240px|alt=書封面]]")
        self.assertNotIn("原文掃描", rebuild_main(cover, self.whole, "書.pdf", [1, 2], "書")["text"])

    def changed(self, old, new):
        self.assertIn(old, self.live)
        return rebuild_main(self.live.replace(old, new, 1), self.whole, "書.pdf", [1, 2], "書")

    def test_line_break_spelling_is_not_an_edit(self):
        same = lambda x, y: self.assertEqual(differences(x, y), [])
        same("甲<br />\n乙<br>丙", "甲<br/>乙<br/>丙")
        self.assertTrue(differences("甲<br />\n\n乙", "甲<br />乙"))

    def test_edits_by_others_are_reported(self):
        self.assertEqual(self.changed("甲。", "申。")["differences"], [dict(現版="申。", 新稿="甲。")])
        extra = "甲。丙　丁。\n\n* 一\n* 二"
        whole, live = self.whole.replace("甲。", extra), self.live.replace("甲。", extra)
        self.assertEqual(rebuild_main(live, whole, "書.pdf", [1, 2], "書")["differences"], [])
        bold = "\'" * 3 + "甲" + "\'" * 3 + "。"
        for old, new in (("甲。丙", "甲。\n\n丙"), ("丙　丁", "丙丁"), ("* 一\n* 二", "*一*二"), ("甲。", "書甲。"), ("甲。", bold)):
            self.assertTrue(rebuild_main(live.replace(old, new, 1), whole, "書.pdf", [1, 2], "書")["differences"], (old, new))

    def test_images_added_by_others_are_never_dropped_silently(self):
        result = self.changed("甲。", "甲。\n\n[[File:別人補相.jpg|thumb|別人寫嘅說明]]")
        self.assertEqual(result["foreign_images"], [("別人補相.jpg", None, "別人寫嘅說明")])
        result = self.changed("甲。", "甲。\n\n[[File:書.pdf|page=2|100px|別人再加]]")
        self.assertEqual(result["foreign_images"], [("書.pdf", 2, "別人再加")])
        result = self.changed("本文\n", "[[File:作者墓誌.jpg|thumb|墓誌]]\n\n本文\n")
        self.assertIn("[[File:作者墓誌.jpg|thumb|墓誌]]", result["text"])
        self.assertEqual((result["facsimiles_removed"], result["foreign_images"]), ([2], []))

    def test_our_own_dropped_facsimile_is_not_taken_for_somebody_elses(self):
        live = "{{header|title=書}}\n\n甲。\n\n[[File:書.pdf|page=2|frameless|800px|alt=原頁]]\n\n[[File:書.pdf|page=2|thumb|別人加]]\n\n乙。"
        got = rebuild_main(live, "甲。\n\n乙。", "書.pdf", [1, 2], dropped=[("書.pdf", 2, "原頁")])
        self.assertEqual(got["facsimiles_retired"], [("書.pdf", 2, "原頁")])
        self.assertEqual(got["foreign_images"], [("書.pdf", 2, "別人加")])
        self.assertEqual(rebuild_main(live, "甲。\n\n乙。", "書.pdf", [1, 2])["facsimiles_retired"], [])

    def test_every_picture_is_accounted_for(self):
        head, own = "{{header|title=書}}\n\n", "[[File:自己上載.jpg|thumb|alt=圖一]]"
        ours = "甲。\n\n乙。\n\n" + own
        # A separate upload that closes the book must not stay behind below the transclusion.
        got = rebuild_main(head + ours + "\n\n[[Category:書]]", ours, "書.pdf", [1])
        self.assertNotIn("自己上載", got["text"])
        self.assertIn("[[Category:書]]", got["text"])
        self.assertEqual((got["foreign_images"], got["images_added"], got["tail_images"]), ([], [], []))
        # Nor when somebody has put a note in front of it: then it would show twice.
        got = rebuild_main(head + "甲。\n\n乙。\n\n後人按。\n\n" + own, ours, "書.pdf", [1])
        self.assertEqual(got["tail_images"], [("自己上載.jpg", None, "圖一")])
        # A picture somebody removed is not put back without a decision, with or without the earlier copy.
        for previous in (None, ours):
            got = rebuild_main(head + "甲。\n\n乙。", ours, "書.pdf", [1], previous=previous)
            self.assertEqual(got["images_added"], [("自己上載.jpg", None, "圖一")])

    def test_crops_on_the_live_page_belong_to_others_unless_identical(self):
        head, scan = "{{header|title=書}}\n\n甲。\n\n", "[[File:書.pdf|page=2|frameless|800px|alt=原頁]]"
        mine = crop("書.pdf", 2, [0, 0, 100, 100], [500, 700], "原頁", 100, 900)
        theirs = crop("書.pdf", 2, [50, 0, 150, 100], [500, 700], "原頁", 100, 900)
        got = rebuild_main(head + theirs + "\n\n乙。", "甲。\n\n乙。", "書.pdf", [1, 2], dropped=[("書.pdf", 2, "原頁")])
        self.assertEqual((got["facsimiles_retired"], got["foreign_images"]), ([], [("書.pdf", 2, "原頁")]))
        got = rebuild_main(head + mine + "\n\n" + theirs + "\n\n乙。", "甲。\n\n" + scan + "\n\n乙。", "書.pdf", [1, 2])
        self.assertEqual(len(got["foreign_images"]), 2)
        got = rebuild_main(head + scan + "\n\n乙。", "甲。\n\n" + mine + "\n\n乙。", "書.pdf", [1, 2])
        self.assertEqual((got["foreign_images"], got["images_added"], got["image_changes"]), ([], [], []))

    def test_end_of_book(self):
        head, last = "{{header|title=書}}\n\n", "合行令仰該縣長遵照辦理切切勿違"
        wide = '<div style="max-width:100%; overflow-x:auto;">\n' + crop("書.pdf", 2, [0, 0, 400, 300], [500, 700], "圖", 600, 900) + "\n</div>"
        got = rebuild_main(head + last + "\n\n[[File:書.pdf|page=2|frameless|alt=圖]]\n\n{{PD}}", last + "\n\n" + wide, "書.pdf", [1, 2])
        self.assertTrue(got["text"].endswith("{{PD}}"))
        for extra in ("此令。", "<ref>別人加註</ref>"):
            with self.assertRaises(PublicationError):
                rebuild_main(head + last + extra + "\n\n{{PD}}", last, "書.pdf", [1])

    def test_differences_show_and_keep_what_readers_see(self):
        long = "字" * 600
        shown = differences(long + "別人加", long)[0]["現版"]
        self.assertIn("別人加", shown)
        for live, ours in (("甲<br />\n* 乙", "甲<br />* 乙"), ("甲<br />\n== 乙 ==", "甲<br />== 乙 =="),
                           ("文。\n\n{{center|{{x-larger|乙}}}}", "文。\n\n乙")):
            self.assertTrue(differences(live, ours), live)
        title = "{{center|{{x-larger|書}}}}\n\n書\n\n甲。"
        for live in ("書\n\n甲。", "{{center|{{x-larger|書}}}}\n\n書\n\n甲。"):
            self.assertEqual(differences(live, title, "書 (某本)"), [])
        self.assertTrue(differences("甲。", title, "書 (某本)"))

    def test_text_added_after_the_book_is_kept(self):
        self.assertIn("後人補註。", self.changed("本文\n", "後人補註。\n\n本文\n")["text"])

    def test_corrections_are_separated_from_edits_by_others(self):
        fixed = self.whole.replace("甲。", "申。")
        self.assertEqual(rebuild_main(self.live, fixed, "書.pdf", [1, 2], "書", previous=self.whole)["differences"], [])
        result = rebuild_main(self.live.replace("甲。", "由。"), fixed, "書.pdf", [1, 2], "書", previous=self.whole)
        self.assertEqual(result["differences"], [dict(現版="由。", 新稿="甲。")])

    def test_adopted_edits_are_settled_and_moved_images_reported(self):
        picture = "\n\n[[File:書.pdf|page=1|frameless|800px|alt=相]]"
        old = self.whole.replace("甲。", "甲。" + picture)
        live = self.live.replace("甲。", "甲。" + picture)
        run = lambda page, new: rebuild_main(page, new, "書.pdf", [1, 2], "書", previous=old)  # noqa: E731
        self.assertEqual((run(live, old)["image_changes"], run(live, old)["foreign_images"]), ([], []))
        moved = live.replace(picture, "").replace("乙。", "乙。" + picture)
        self.assertTrue(run(moved, old)["image_changes"])
        fixed = live.replace("乙。", "已。")
        with self.assertRaises(PublicationError):
            run(fixed, old)
        self.assertEqual(run(fixed, old.replace("乙。", "已。"))["differences"], [])
        self.assertEqual(run(live, old.replace("乙。", "已。"))["corrections"], [dict(現版="乙。", 新稿="已。")])

    def three_way(self, live, new, previous):
        wrap = lambda text: self.live.replace("甲。\n\n== 題 ==\n\n乙。", text)  # noqa: E731
        return rebuild_main(wrap(live), new, "書.pdf", [1, 2], "書", previous=previous)["differences"]

    def test_same_words_elsewhere_do_not_settle_an_edit(self):
        base = "== 一 ==\n\n=== （一） ===\n\n=== （二） ===\n\n== 二 ==\n\n=== （一） ===\n\n尾。"
        fixed = "=== （二） ===".join(base.rsplit("=== （一） ===", 1))
        self.assertTrue(self.three_way(fixed, base, base))
        self.assertEqual(self.three_way(fixed, fixed, base), [])
        base = "同前\n\n甲。\n\n乙。\n\n尾。"
        self.assertTrue(self.three_way("同前\n\n甲。\n\n同前\n\n乙。\n\n尾。", base, base))
        base = "甲。\n\n乙。\n\n乙。\n\n尾。"
        self.assertTrue(self.three_way("申。\n\n乙。\n\n尾。", "申。\n\n乙。\n\n乙。\n\n尾。", base))
        self.assertEqual(self.three_way("甲。\n\n尾。", "甲。\n\n尾。", "甲。\n\n乙。\n\n尾。"), [])
        self.assertEqual(self.three_way("申。\n\n乙。\n\n尾。", "申。\n\n丁。\n\n尾。", "甲。\n\n乙。\n\n尾。"), [])

    def test_a_foreign_image_does_not_hide_other_image_changes(self):
        picture = "\n\n[[File:書.pdf|page=1|frameless|800px|alt=相]]"
        old = self.whole.replace("甲。", "甲。" + picture)
        live = self.live.replace("甲。", "甲。" + picture.replace("alt=相", "alt=改正說明") + "\n\n[[File:x.jpg|thumb|新圖]]")
        result = rebuild_main(live, old, "書.pdf", [1, 2], "書")
        self.assertEqual(result["foreign_images"], [("x.jpg", None, "新圖")])
        self.assertEqual(len(result["image_changes"]), 1)

    def test_already_transcluded_page_is_refused(self):
        with self.assertRaises(PublicationError):
            rebuild_main(self.live + '<pages index="書.pdf" from=1 to=2 />', self.whole, "書.pdf", [1, 2])
        for tag in ("{{Page:書.pdf/1}}", "{{#section:Page:書.pdf/1|下}}", "{{transclude pages|書.pdf|1|2}}"):
            with self.assertRaises(PublicationError):
                rebuild_main(self.live + tag, self.whole, "書.pdf", [1, 2])

    def test_simulation_inserts_newline_before_block_syntax(self):
        text = simulate([self.page, dict(self.page, body="{| \n|}")], "書.pdf", [1, 2])
        self.assertIn("</span>\n{|", text)


class FakeWiki:
    def __init__(self, bot=False, pages=None, name="某用戶"):
        self.pages, self.bot, self.name, self.edits, self.talk = dict(pages or {}), bot, name, [], 1
        self.revs = {title: 7 for title in self.pages}
        self.gone = set()
        self.others = []
        self.next = 100

    def request(self, params, post=False):
        if params.get("meta") == "userinfo":
            extra = ["bot"] if self.bot else []
            return {"query": {"userinfo": {"name": self.name, "groups": ["user", *extra], "rights": ["edit", *extra]}}}
        if params.get("list") == "usercontribs":
            return {"query": {"usercontribs": [{"timestamp": self.others.pop(0)}] if self.others else []}}
        if params.get("list") == "logevents":
            return {"query": {"logevents": [1] if params["letitle"] in self.gone else []}}
        rows = []
        for title in params["titles"].split("|"):
            rows.append(dict(title=title, revisions=[dict(revid=self.revs[title], user="某", slots={"main": {"content": self.pages[title]}})])
                        if title in self.pages else dict(title=title, missing=True))
        return {"query": {"pages": rows}}

    @staticmethod
    def _pages(data):
        return data["query"]["pages"]

    def page(self, title):
        if title.startswith("User talk:"):
            return dict(missing=False, revid=self.talk, content="")
        return dict(missing=title not in self.pages, revid=self.revs.get(title), content=self.pages.get(title))

    def edit(self, title, text, summary, base_revision=None, create_only=False, bot=False, start_timestamp=None):
        if create_only and title in self.pages:
            raise AssertionError("overwrite")
        self.edits.append(dict(title=title, summary=summary, base=base_revision, bot=bot, start=start_timestamp))
        self.next += 1
        self.pages[title], self.revs[title] = text, self.next
        return dict(revid=self.next, status="created")


class FakeCommons:
    def __init__(self, sha1="s", pages=2):
        self.info = dict(sha1=sha1, pagecount=pages, width=900)

    def file_info(self, title):
        return self.info


class NoteMarkTests(unittest.TestCase):
    def test_marks_between_notes_go_after_the_run(self):
        from publisher.pages_workflow import note_marks_last
        body = "文[^1]字[^2]\n<!-- scan 3 -->\n\n[^1]: 甲<!-- scan 4 -->\n[^2]: 乙\n\n## 下章\n"
        self.assertEqual(note_marks_last(body), "文[^1]字[^2]\n<!-- scan 3 -->\n\n[^1]: 甲\n[^2]: 乙\n\n<!-- scan 4 -->\n\n## 下章\n")
        self.assertEqual(note_marks_last("[^1]: 甲<!-- scan 4 -->\n\n文"), "[^1]: 甲\n\n<!-- scan 4 -->\n\n文")

    def test_scrolling_box_around_a_table_is_not_a_difference(self):
        from publisher.page_site import differences
        table = '{| class="wikitable"\n|-\n| 甲\n|}'
        self.assertEqual(differences('文\n\n<div style="max-width:100%; overflow-x:auto;">\n' + table + "\n</div>\n\n尾", "文\n\n" + table + "\n\n尾"), [])

    def test_style_punctuation_is_not_a_difference(self):
        from publisher.page_site import differences
        self.assertEqual(differences('<td style="width:1%">   <b>甲</b>', '<td style="width:1%;"> <b>甲</b>'), [])
        self.assertTrue(differences('<td style="width:1%"> 甲', '<td style="width:2%;"> 甲'))

    def test_notes_follow_the_order_they_are_cited(self):
        from publisher.pages_workflow import note_marks_last
        self.assertEqual(note_marks_last("文[^b]字[^a]\n\n[^a]: 甲\n[^b]: 乙\n\n文"), "文[^b]字[^a]\n\n[^b]: 乙\n[^a]: 甲\n\n文")

    def test_spaces_in_heading_marks_are_not_a_difference(self):
        from publisher.page_site import differences
        self.assertEqual(differences("==甲乙==\n\n文字", "== 甲乙 ==\n\n文字"), [])
        self.assertTrue(differences("==甲乙==\n\n文字", "=== 甲乙 ===\n\n文字"))
        self.assertEqual(differences("Etats-Unis; d'Am", "Etats&#45;Unis&#59; d&#39;Am"), [])


class DrawnChartTests(unittest.TestCase):
    def test_chart_drawn_as_a_table_keeps_its_layout(self):
        from md_wikitext import convert
        chart = '<table style="border-collapse:collapse;width:100%"><tr><td colspan="2" style="border:0"><div style="border:1px solid #000">甲&amp;部</div></td></tr></table>'
        text = convert("前\n\n" + chart + "\n\n後\n", {})["wikitext"]
        self.assertIn('<div style="overflow-x:auto;max-width:100%;"><table style="border-collapse:collapse;width:100%"><tr><td colspan="2" style="border:0">', text)
        self.assertIn("甲&amp;部", text)

    def test_column_widths_go_to_the_first_row(self):
        from md_wikitext import convert
        cols = '<table style="width:100%"><colgroup><col style="width:40%"><col style="width:60%"></colgroup><tbody>'
        text = convert(cols + "<tr><td>甲</td><td>乙</td></tr></tbody></table>\n", {})["wikitext"]
        self.assertIn('<tr><td style="width:40%">甲</td><td style="width:60%">乙</td></tr>', text)
        self.assertNotIn("tbody", text)
        # A first row that does not cover every column cannot carry the widths, so an empty row does.
        text = convert(cols + "<tr><td>甲</td></tr><tr><td>乙</td><td>丙</td></tr></tbody></table>\n", {})["wikitext"]
        self.assertIn('<tr><td style="border:0;padding:0;height:0.6em;width:40%"></td><td style="border:0;padding:0;height:0.6em;width:60%"></td></tr><tr><td>甲</td></tr>', text)

    def test_existing_empty_row_takes_the_widths(self):
        from md_wikitext import convert
        chart = '<table style="width:100%"><colgroup><col style="width:40%"><col style="width:60%"></colgroup><tbody><tr><td style="border:0"></td><td style="border:0"></td></tr><tr><td>甲</td><td>乙</td></tr></tbody></table>'
        text = convert(chart + "\n", {})["wikitext"]
        self.assertIn('<tr><td style="border:0;width:40%"></td><td style="border:0;width:60%"></td></tr><tr><td>甲</td>', text)
        self.assertEqual(text.count("<tr>"), 2)

    def test_first_row_with_a_merged_cell_adds_the_widths_up(self):
        from md_wikitext import convert
        chart = '<table style="width:100%"><colgroup><col style="width:2.5%"><col style="width:2.5%"><col style="width:95%"></colgroup><tbody><tr><td colspan="2" style="border:0">甲</td><td>乙</td></tr></tbody></table>'
        self.assertIn('<tr><td colspan="2" style="border:0;width:5%">甲</td><td style="width:95%">乙</td></tr>', convert(chart + "\n", {})["wikitext"])

    def test_table_inside_a_list_item_stays_html(self):
        from md_wikitext import convert
        text = convert('<ul>\n<li><p>甲：</p>\n<table>\n<tr><td rowspan="2">乙</td></tr>\n</table></li>\n</ul>\n', {})["wikitext"]
        self.assertIn('<li><p>甲：</p> <table> <tr><td rowspan="2">乙</td></tr> </table></li>', text)

    def test_unsafe_chart_markup_is_refused(self):
        from md_wikitext import ConversionError, convert
        for bad in ('<table style="background:url(x)"><tr><td>甲</td></tr></table>', '<table style="width:1%"><tr><td onclick="x">甲</td></tr></table>',
                    '<table style="width:1%"><tr><td><a href="x">甲</a></td></tr></table>'):
            with self.assertRaises(ConversionError):
                convert(bad + "\n", {})


class NotePreviewTests(unittest.TestCase):
    def test_note_list_may_sit_on_another_page(self):
        from publisher.pages_workflow import _notes_apart
        one = '<p>文<sup id="r1" class="reference"><a href="#n1">[1]</a></sup></p><p>尾</p><ol class="references"><li id="n1"><span class="mw-cite-backlink">↑</span> <span class="reference-text">註甲</span></li></ol>'
        two = '<p>文<sup id="r1" class="reference"><a href="#n1">[9]</a></sup></p><ol class="references"><li id="n1"><span class="mw-cite-backlink">↑</span> <span class="reference-text">註甲</span></li></ol><p>尾</p>'
        self.assertEqual(_notes_apart(one), _notes_apart(two))
        self.assertNotEqual(_notes_apart(one), _notes_apart(two.replace("註甲", "註乙")))


class DescriptiveRootTests(unittest.TestCase):
    def test_root_that_only_lists_the_parts_is_left_out(self):
        from publisher.pages_workflow import _parts
        start = dict(張=1, 頁中=False, 開頭="")
        row = {"文庫主頁": "甲書", "頁": [{"頁名": "甲書/上", "分頁起點": start}, {"頁名": "甲書/下", "分頁起點": dict(start, 張=5)}]}
        with self.assertRaises(PublicationError):
            _parts(row)
        self.assertEqual([x["title"] for x in _parts(dict(row, 主頁只列目錄=True))], ["甲書/上", "甲書/下"])


class SplitFileTests(unittest.TestCase):
    def test_pages_count_on_into_the_next_file(self):
        from publisher.page_site import SplitFile, embed, scan_page
        book = SplitFile([("甲1.pdf", "a", 3), ("甲2.pdf", "b", 2)])
        self.assertEqual([scan_page(book, n) for n in (1, 3, 4, 5)], ["Page:甲1.pdf/1", "Page:甲1.pdf/3", "Page:甲2.pdf/1", "Page:甲2.pdf/2"])
        self.assertEqual(scan_page("乙.pdf", 9), "Page:乙.pdf/9")
        with self.assertRaises(PublicationError):
            scan_page(book, 6)
        text = embed(book, [3, 4])
        self.assertIn("{{Page:甲1.pdf/3}}", text)
        self.assertIn("|page=Page:甲2.pdf/1|num=4}}", text)

    def test_every_file_is_checked(self):
        from publisher import pages_workflow as F

        class Commons:
            def file_info(self, name):
                return {"甲1.pdf": dict(sha1="a", pagecount=3), "甲2.pdf": dict(sha1="b", pagecount=2)}[name]
        row = {"共享資源檔": "甲1.pdf", "共享資源SHA1": "a", "續檔": [{"共享資源檔": "甲2.pdf", "共享資源SHA1": "b"}]}
        book = F._scan_files(Commons(), row)
        self.assertEqual(book.parts, [("甲1.pdf", "a", 3), ("甲2.pdf", "b", 2)])
        F._check_files(Commons(), book, "a", 5)
        with self.assertRaises(PublicationError):
            F._check_files(Commons(), book, "a", 6)
        row["續檔"][0]["共享資源SHA1"] = "x"
        with self.assertRaises(PublicationError):
            F._check_files(Commons(), F._scan_files(Commons(), row), "a", 5)


class AdoptTests(unittest.TestCase):
    def test_named_revision_of_someone_else_can_be_replaced(self):
        import tempfile
        from unittest import mock
        from publisher import pages_workflow as F
        theirs = '<noinclude><pagequality level="1" user="別人" /></noinclude>舊文<noinclude></noinclude>'
        ours = '<noinclude><pagequality level="1" user="我" /></noinclude>新文<noinclude></noinclude>'
        with tempfile.TemporaryDirectory() as d, mock.patch.object(F, "existing_pages", return_value={7: dict(content=theirs, revid=5, user="別人")}):
            work = Path(d)
            self.assertEqual(len(F.compare_existing(None, work, "甲.pdf", {7: ours})["conflict"]), 1)
            F.adopt_versions(work, "甲.pdf", ["7:5"])
            self.assertEqual(F.compare_existing(None, work, "甲.pdf", {7: ours})["update"], [7])
            F.adopt_versions(work, "甲.pdf", ["7:4"])
            self.assertEqual(len(F.compare_existing(None, work, "甲.pdf", {7: ours})["conflict"]), 1)


class PublishTests(unittest.TestCase):
    def setUp(self):
        quick = mock.patch.object(flow, "HANDOVER", 0)
        quick.start()
        self.addCleanup(quick.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.clock = [1000.0]
        self.naps = []
        self.write_job()

    def write_job(self, **change):
        pages = [dict(SiteTests.page, scan=i + 1, body=x) for i, x in enumerate("甲乙")]
        names = {"index.wiki": "索引", "main-00.wiki": "主頁", "whole-00.wiki": "甲乙", "previous-00.wiki": "舊"}
        names |= {f"pages/{n:04d}.wiki": page_text(p, "帳號") for n, p in enumerate(pages, 1)}
        for name, text in names.items():
            (self.work / name).parent.mkdir(exist_ok=True)
            (self.work / name).write_text(text, encoding="utf-8")
        self.job = dict(title="書", filename="書.pdf", commons_sha1="s", sources=[1, 2], pages=pages, blockers=[],
                        mains=[dict(title="書", file="main-00.wiki", whole="whole-00.wiki", previous="previous-00.wiki", begin=0, end=2,
                                    first="", last="", base_revision=5)],
                        account="某用戶", prepared_utc="2026-12-21T00:00:00.000+00:00", watched=["User talk:某用戶", "Talk:書"], excluded=[], index_revision=7,
                        files={n: digest(self.work / n) for n in names}) | change
        self.job["seal"] = flow._seal(self.job)
        json_write(self.work / flow.JOB, self.job)

    def tearDown(self):
        self.tmp.cleanup()

    def run_stage(self, wiki, stage, commons=None, **kw):
        args = SimpleNamespace(workdir=str(self.work), credentials=None, stage=stage, limit=kw.get("limit", 0),
                               gap=kw.get("gap", 0), talk_seen=kw.get("talk_seen", [1]), keep=kw.get("keep"), recreate=kw.get("recreate"))

        def sleep(seconds):
            self.naps.append(round(seconds))
            self.clock[0] += seconds
        with mock.patch.object(flow, "_login", return_value=(commons or FakeCommons(), wiki)), \
                mock.patch.object(flow, "STAMPS", self.work / "stamps"), \
                mock.patch.object(flow.time, "sleep", side_effect=sleep), \
                mock.patch.object(flow.time, "time", side_effect=lambda: self.clock[0]), \
                contextlib.redirect_stdout(io.StringIO()):
            return flow.publish(args)

    def test_order_is_index_then_pages_then_main(self):
        wiki = FakeWiki()
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "pages")
        self.run_stage(wiki, "index")
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "main")
        self.run_stage(wiki, "pages")
        self.run_stage(wiki, "main")
        self.assertEqual([e["title"] for e in wiki.edits], ["Index:書.pdf", "Page:書.pdf/1", "Page:書.pdf/2", "書"])
        self.assertEqual((wiki.edits[-1]["base"], wiki.edits[1]["start"], wiki.edits[1]["bot"]), (5, "2026-12-21T00:00:00Z", False))

    def test_interval_holds_across_stages_and_runs(self):
        wiki = FakeWiki()
        self.run_stage(wiki, "index", gap=1)
        for _ in range(2):
            self.run_stage(wiki, "pages", limit=1)
        self.run_stage(wiki, "main")
        self.assertEqual(self.naps, [flow.SLOW] * 3)

    def test_bot_interval_flag_and_resume(self):
        wiki = FakeWiki(bot=True, pages={"Index:書.pdf": "索引"})
        result = self.run_stage(wiki, "pages", limit=1)
        self.assertEqual((result["written"], result["left"], result["gap"]), (1, 1, flow.FAST))
        result = self.run_stage(wiki, "pages")
        self.assertEqual((result["written"], result["left"]), (1, 0))
        self.assertTrue(all(e["bot"] for e in wiki.edits))

    def test_existing_different_page_stops_until_reviewed(self):
        other = page_text(dict(SiteTests.page, body="別人已校"), "他人")
        wiki = FakeWiki(pages={"Index:書.pdf": "索引", "Page:書.pdf/2": other})
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "pages")
        self.assertEqual(wiki.edits, [])
        self.assertEqual(self.run_stage(wiki, "pages", keep=["2:7"])["kept"], [2])
        self.run_stage(wiki, "main")
        self.assertEqual(wiki.pages["Page:書.pdf/2"], other)

    def improve(self, wiki, change):
        wiki.pages["Page:書.pdf/1"] = change(wiki.pages["Page:書.pdf/1"])
        wiki.revs["Page:書.pdf/1"] = 999

    def test_lost_section_tags_stop_the_main_page(self):
        mains = [dict(self.job["mains"][0], first="上", last="")]
        wiki = FakeWiki()
        self.write_job(mains=mains)
        self.run_stage(wiki, "index")
        self.run_stage(wiki, "pages")
        with self.assertRaisesRegex(PublicationError, "冇分段"):
            self.run_stage(wiki, "main")
        self.assertNotIn("書", [e["title"] for e in wiki.edits])

    def test_reverted_main_page_is_not_skipped_quietly(self):
        wiki = FakeWiki()
        for stage in ("index", "pages", "main"):
            self.run_stage(wiki, stage)
        wiki.pages["書"], wiki.revs["書"] = "原來正文", 999
        with self.assertRaisesRegex(PublicationError, "俾人改返"):
            self.run_stage(wiki, "main")
        wiki.pages["書"] = '有人改過頁首 <pages index="書.pdf" from="1" to="2" />'
        self.run_stage(wiki, "main")
        self.assertEqual([e["title"] for e in wiki.edits].count("書"), 1)

    def test_raised_level_passes_but_changed_text_needs_review(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        self.improve(wiki, lambda t: t.replace('level="1"', 'level="3"'))
        self.assertEqual(self.run_stage(wiki, "pages")["improved"], [1])
        self.improve(wiki, lambda t: t.replace("甲", "申"))
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "main")
        self.assertEqual(self.run_stage(wiki, "main", keep=["1:999"])["kept"], [1])

    def test_blanked_page_never_goes_live(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        for change in (lambda t: t.replace("甲", ""), lambda t: t.replace('level="1"', 'level="0"')):
            before = wiki.pages["Page:書.pdf/1"]
            self.improve(wiki, change)
            with self.assertRaises(PublicationError):
                self.run_stage(wiki, "main", keep=["1:999"])
            wiki.pages["Page:書.pdf/1"] = before
        self.assertNotIn("書", wiki.pages)

    def test_pages_are_checked_again_after_waiting_for_the_lock(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        original = flow.paced

        @contextlib.contextmanager
        def slow(*args):
            with original(*args) as stamp:
                del wiki.pages["Page:書.pdf/1"]
                yield stamp
        with mock.patch.object(flow, "paced", slow), self.assertRaises(PublicationError):
            self.run_stage(wiki, "main")
        self.assertNotIn("書", wiki.pages)

    def test_own_untouched_page_can_be_corrected(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        page = dict(SiteTests.page, body="申")
        (self.work / "pages/0001.wiki").write_text(page_text(page, "帳號"), encoding="utf-8")
        job = self.job | dict(pages=[page, self.job["pages"][1]], files=self.job["files"] | {"pages/0001.wiki": digest(self.work / "pages/0001.wiki")})
        job["seal"] = flow._seal(job)
        json_write(self.work / flow.JOB, job)
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "main")
        self.assertEqual(self.run_stage(wiki, "pages")["written"], 1)
        self.assertEqual((wiki.edits[-1]["summary"], wiki.edits[-1]["base"]), (flow.FIX_SUMMARY, 101))
        self.assertIn("申", wiki.pages["Page:書.pdf/1"])

    def test_deleted_page_is_not_recreated(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        del wiki.pages["Page:書.pdf/1"]
        count = len(wiki.edits)
        for stage in ("pages", "main"):
            with self.assertRaises(PublicationError):
                self.run_stage(wiki, stage)
        self.assertEqual(len(wiki.edits), count)
        self.assertEqual(self.run_stage(wiki, "pages", recreate=["Page:書.pdf/1"])["written"], 1)

    def test_deleted_index_needs_agreement(self):
        wiki = FakeWiki()
        self.run_stage(wiki, "index")
        del wiki.pages["Index:書.pdf"]
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "index")
        self.run_stage(wiki, "index", recreate=["Index:書.pdf"])
        self.assertIn("Index:書.pdf", wiki.pages)

    def test_deletion_log_guards_a_fresh_folder(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        wiki.gone = {"Page:書.pdf/1"}
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "pages")
        self.assertEqual(wiki.edits, [])
        self.assertEqual(self.run_stage(wiki, "pages", recreate=["Page:書.pdf/1"])["written"], 2)

    def test_edits_by_other_programs_on_the_account_count(self):
        stamp = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s))  # noqa: E731
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        wiki.others = [stamp(990), stamp(990)]
        self.run_stage(wiki, "pages", limit=1)
        self.assertEqual(self.naps, [52])
        self.clock[0] += 500
        now = self.clock[0]
        wiki.others = [stamp(now + 62 * i - 5) for i in range(4)]
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "pages")
        self.assertEqual(len(wiki.edits), 1)

    def test_foreign_index_stops_pages(self):
        self.write_job(index_revision=None)
        wiki = FakeWiki(pages={"Index:書.pdf": "別人嘅索引"})
        with self.assertRaises(PublicationError):
            self.run_stage(wiki, "pages")
        self.assertEqual(wiki.edits, [])

    def test_approved_index_of_someone_else_is_filled_in(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "空範本"})
        self.run_stage(wiki, "index")
        self.assertEqual((wiki.pages["Index:書.pdf"], wiki.edits[0]["base"]), ("索引", 7))
        # Changed again after it was approved: nothing is written.
        (self.work / flow.JOURNAL).unlink()
        wiki = FakeWiki(pages={"Index:書.pdf": "空範本"})
        wiki.revs["Index:書.pdf"] = 8
        with self.assertRaises(AssertionError):
            self.run_stage(wiki, "index")
        self.assertEqual(wiki.edits, [])

    def test_split_book_writes_both_index_pages_and_every_page(self):
        (self.work / "index-2.wiki").write_text("索引二", encoding="utf-8")
        files = dict(self.job["files"]) | {"index-2.wiki": digest(self.work / "index-2.wiki")}
        self.write_job(parts=[["書.pdf", "s", 1], ["書二.pdf", "t", 1]], files=files, index_revision=None,
                       indexes=[dict(title="Index:書.pdf", file="index.wiki", revision=None, begin=0), dict(title="Index:書二.pdf", file="index-2.wiki", revision=None, begin=1)])

        class Commons:
            def file_info(self, name):
                return dict(sha1={"書.pdf": "s", "書二.pdf": "t"}[name], pagecount=1)
        wiki = FakeWiki(pages={"書": "舊"})
        wiki.revs["書"] = 5
        self.run_stage(wiki, "index", Commons())
        self.assertEqual({"Index:書.pdf": "索引", "Index:書二.pdf": "索引二"}, {k: v for k, v in wiki.pages.items() if k.startswith("Index:")})
        self.run_stage(wiki, "pages", Commons())
        self.assertEqual(sorted(k for k in wiki.pages if k.startswith("Page:")), ["Page:書.pdf/1", "Page:書二.pdf/1"])

    def test_interval_counts_from_the_attempt_when_the_run_is_killed(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        with mock.patch.object(flow, "STAMPS", self.work / "stamps"), mock.patch.object(flow.time, "time", return_value=500.0):
            with flow.paced("某用戶", 62) as stamp:
                stamp()
                written = [f.read_text() for f in (self.work / "stamps").glob("write-*")]
        self.assertEqual(written, ["500.0"])
        self.assertEqual(self.run_stage(wiki, "pages", limit=1, gap=float("nan"))["gap"], flow.SLOW)

    def test_lock_is_free_before_the_same_writer_can_ask_again(self):
        free = []

        def pause(seconds):
            stream = next((self.work / "stamps").glob("write-*")).open("a+")
            with stream:
                flow.fcntl.flock(stream, flow.fcntl.LOCK_EX | flow.fcntl.LOCK_NB)
            free.append(seconds)
        with mock.patch.object(flow, "STAMPS", self.work / "stamps"), mock.patch.object(flow, "HANDOVER", 1), \
                mock.patch.object(flow.time, "sleep", pause):
            with flow.paced("某用戶", 62):
                pass
        self.assertEqual(free, [1])

    def test_half_written_journal_line_is_ignored(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages", limit=1)
        with (self.work / flow.JOURNAL).open("a", encoding="utf-8") as stream:
            stream.write('{"title": "Page:書')
        self.assertEqual(self.run_stage(wiki, "pages")["written"], 1)

    def test_crash_between_edit_and_journal_is_recovered(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        flow._write_journal(self.work, title="Page:書.pdf/1", state="準備寫", stage="pages")
        wiki.pages["Page:書.pdf/1"], wiki.revs["Page:書.pdf/1"] = page_text(self.job["pages"][0], "某用戶"), 50
        self.assertEqual(self.run_stage(wiki, "pages")["written"], 1)
        self.assertEqual(flow.journal_rows(self.work)["Page:書.pdf/1"]["revid"], 50)

    def test_new_talk_message_stops_until_a_person_has_read_it(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages", limit=1)
        wiki.talk = 2
        for stage in ("pages", "pages", "main"):
            with self.assertRaises(PublicationError):
                self.run_stage(wiki, stage)
        self.assertEqual(len(wiki.edits), 1)
        for seen in ([], [1], [3]):
            with self.assertRaises(PublicationError):
                self.run_stage(wiki, "pages", talk_seen=seen)
        self.assertEqual(self.run_stage(wiki, "pages", talk_seen=[2])["written"], 1)

    def test_unread_message_survives_a_new_prepare(self):
        wiki = FakeWiki()
        with mock.patch.object(flow, "STAMPS", self.work / "stamps"):
            self.assertEqual(flow.unread(wiki, ["User talk:某用戶"], [1]), [])
            wiki.talk = 2
            for _ in range(2):
                self.assertEqual(flow.unread(wiki, ["User talk:某用戶"]), ["User talk:某用戶（修訂 2）"])

    def test_changed_source_file_or_account_is_refused(self):
        wiki = FakeWiki()
        for commons in (FakeCommons(sha1="新"), FakeCommons(pages=3)):
            with self.assertRaises(PublicationError):
                self.run_stage(wiki, "index", commons)
        with self.assertRaises(PublicationError):
            self.run_stage(FakeWiki(name="另一帳號"), "index")
        self.assertEqual(wiki.edits, [])

    def test_blocked_or_tampered_job_is_refused(self):
        self.write_job(blockers=["預覽未通過"])
        with self.assertRaises(PublicationError):
            self.run_stage(FakeWiki(), "index")
        self.write_job()
        (self.work / "main-00.wiki").write_text("改過", encoding="utf-8")
        with self.assertRaises(PublicationError):
            self.run_stage(FakeWiki(), "index")
        self.write_job()
        for key, value in (("sources", [2, 1]), ("pages", [dict(SiteTests.page, body="竄改"), self.job["pages"][1]])):
            json_write(self.work / flow.JOB, self.job | {key: value})
            with self.assertRaises(PublicationError):
                self.run_stage(FakeWiki(), "index")
        self.write_job(files={k: v for k, v in self.job["files"].items() if k != "main-00.wiki"})
        with self.assertRaises(PublicationError):
            self.run_stage(FakeWiki(), "index")

    def verify(self, wiki, main, listed=(), titles=()):
        class Parser(FakeWiki):
            def request(self, params, post=False):
                return {"parse": {"text": main, "revid": 9, "sections": [dict(level=str(a), line=b) for a, b in listed]}} if params.get("action") == "parse" else super().request(params, post)

            def parse(self, text, title):
                return {"html": re.sub(r"<span>.*?</span>", "", text) if "prp-pages-output" in text else f"<p>{text}</p>", "sections": list(titles)}
        site = Parser(pages=wiki.pages)
        with mock.patch.object(flow, "_login", return_value=(FakeCommons(), site)):
            return flow.verify(SimpleNamespace(workdir=str(self.work), credentials=None))

    def test_subpages_are_replaced_before_the_root(self):
        extra = {f"{n}-01.wiki": x for n, x in (("main", "分頁"), ("whole", "乙"), ("previous", "舊分頁"))}
        for name, text in extra.items():
            (self.work / name).write_text(text, encoding="utf-8")
        root = self.job["mains"][0]
        sub = root | dict(title="書/下", file="main-01.wiki", whole="whole-01.wiki", previous="previous-01.wiki", begin=1, base_revision=6)
        self.job["mains"], self.job["files"] = [root, sub], self.job["files"] | {n: digest(self.work / n) for n in extra}
        self.job["seal"] = flow._seal(self.job)
        json_write(self.work / flow.JOB, self.job)
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        self.run_stage(wiki, "main")
        self.assertEqual([(e["title"], e["base"]) for e in wiki.edits[-2:]], [("書/下", 6), ("書", 5)])
        self.assertEqual(self.run_stage(wiki, "main")["mains"], [])

    def test_verify_checks_the_whole_text_even_after_others_edit(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        self.run_stage(wiki, "pages")
        region = '<div class="prp-pages-output" lang="zh-Hant">\n%s\n</div>'
        self.assertTrue(self.verify(wiki, region % "甲乙")["ok"])
        self.improve(wiki, lambda t: t.replace('level="1"', 'level="3"'))
        self.assertTrue(self.verify(wiki, region % "甲乙")["ok"])
        for bad in ("甲", "", "甲乙甲乙", "乙甲"):
            self.assertFalse(self.verify(wiki, region % bad)["ok"], bad)
        self.assertFalse(self.verify(wiki, "<p>甲乙</p>")["ok"])
        titles = [(2, "第一章"), (3, "一")]
        self.assertTrue(self.verify(wiki, region % "甲乙", [(2, "第一章"), (3, "<i>一</i>"), (2, "註釋")], titles)["ok"])
        for listed in ([], titles[:1], [(2, "第一章"), (2, "一")], titles[::-1]):
            self.assertFalse(self.verify(wiki, region % "甲乙", listed, titles)["ok"], listed)

    def test_paragraph_comparison_sees_merged_paragraphs(self):
        self.assertNotEqual(flow.paragraphs("<p>甲</p><p>乙</p>"), flow.paragraphs("<p>甲乙</p>"))
        self.assertEqual(flow.paragraphs('<div class="prp-pages-output"><p>甲\n</p><div class="wst-nop"></div><p>乙</p></div>'), ["甲", "乙"])

    def test_leak_detection(self):
        self.assertEqual(flow.leaks("<p>甲</p>"), [])
        self.assertTrue(flow.leaks("<p>== 題 ==</p>"))
        self.assertTrue(flow.leaks("<p>|- 甲</p>"))



class PrepareTests(unittest.TestCase):
    """The whole prepare step on a two-part book in a throwaway library."""

    TEXT = ("---\ntitle: 書\n---\n<!-- scan 1 -->\n\n上篇文字。\n\n![第1張](images/1.jpg)\n\n<!-- scan 2 -->\n\n上篇末。\n\n"
            "<!-- scan 3 -->\n\n## 下篇\n\n下篇文字。\n\n<!-- scan 4 -->\n\n下篇末。\n")
    ROOT = "{{header|title=書}}\n{{robot made}}\n\n上篇文字。\n\n[[File:書.pdf|page=1|frameless|800px|alt=第1張]]\n\n上篇末。\n\n* [[書/下篇]]"
    PART = "{{header|title=書/下篇}}\n{{robot made}}\n\n== 下篇 ==\n\n下篇文字。\n\n下篇末。\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        folder = self.root / "藏書/MH0001"
        folder.mkdir(parents=True)
        (self.root / "工具").mkdir()
        (self.root / "工具/共用.py").write_text(f"def record_dir(r):\n    return {str(self.root / '藏書')!r} + '/' + r\n", encoding="utf-8")
        (folder / "記錄.yaml").write_text("author: [某]\ntexts:\n- file: 書.md\n", encoding="utf-8")
        (folder / "書.md").write_text(self.TEXT, encoding="utf-8")
        start = lambda n, text: {"張": n, "頁中": False, "開頭": text}
        (self.root / "對照.jsonl").write_text(flow.json.dumps({
            "登錄號": "MH0001", "文庫主頁": "書", "共享資源檔": "書.pdf", "共享資源SHA1": "s",
            "頁": [{"頁名": "書", "分頁起點": start(1, "上篇文字"), "圖片": [{"本機": "images/1.jpg", "檔名": "書.pdf", "張": 1}]},
                  {"頁名": "書/下篇", "分頁起點": start(3, "下篇"), "圖片": []}]}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.wiki = FakeWiki(pages={"書": self.ROOT, "書/下篇": self.PART})
        self.addCleanup(sys.modules.pop, "共用", None)

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, **decided):
        (self.root / "決定.json").write_text(flow.json.dumps(decided or {"書影": {"images/1.jpg": {"處理": "刪", "理由": "文字已錄"}}}), encoding="utf-8")
        args = SimpleNamespace(library=str(self.root), record="MH0001", mapping=str(self.root / "對照.jsonl"), workdir=str(self.root / "工作"),
                               decisions=str(self.root / "決定.json"), previous_text=None, account=None, watch=None, credentials=None,
                               talk_seen=[1], keep=None, recreate=None)
        with mock.patch.object(flow, "_login", return_value=(FakeCommons(pages=4), self.wiki)), \
                mock.patch.object(flow, "STAMPS", self.root / "stamps"), \
                mock.patch.object(flow, "preview", return_value={"ok": True}):
            return flow.prepare(args)

    def test_clean_book(self):
        job = self.prepare()
        self.assertEqual((job["blockers"], job["facsimiles_retired"]), ([], [1]))
        text = (self.root / "工作/main-01.wiki").read_text(encoding="utf-8")
        self.assertIn("{{Page:書.pdf/3}}<!--\n-->", text)
        self.assertNotIn("{{Page:書.pdf/2}}", text)

    def test_only_the_part_that_showed_a_facsimile_may_lose_it(self):
        self.wiki.pages["書/下篇"] = self.PART.replace("下篇文字。", "下篇文字。\n\n[[File:書.pdf|page=1|thumb|alt=第1張]]")
        self.assertIn("會刪走唔係我方加嘅圖", self.prepare()["blockers"])
        drop = {"書影": {"images/1.jpg": {"處理": "刪", "理由": "文字已錄"}}}
        self.assertEqual(self.prepare(**drop, 已核={"捨棄圖片:書.pdf|1|第1張": "睇過"})["blockers"], [])
        self.assertNotEqual(self.prepare(**drop, 已核={"捨棄圖片:書.pdf": "太闊"})["blockers"], [])

    def test_missing_picture_needs_a_decision(self):
        self.wiki.pages["書"] = self.ROOT.replace("[[File:書.pdf|page=1|frameless|800px|alt=第1張]]\n\n", "")
        keep = {"書影": {"images/1.jpg": {"處理": "留", "理由": "插圖"}}}
        self.assertEqual(self.prepare(**keep)["blockers"], ["新稿有主頁現版冇嘅圖"])
        self.assertEqual(self.prepare(**keep, 已核={"補回圖:書.pdf|1|第1張": "睇過"})["blockers"], [])

    def test_separate_uploads_can_be_dropped_too(self):
        path = self.root / "對照.jsonl"
        path.write_text(path.read_text(encoding="utf-8").replace('"檔名": "書.pdf", "張": 1', '"檔名": "第1張.jpg"'), encoding="utf-8")
        self.wiki.pages["書"] = self.ROOT.replace("書.pdf|page=1", "第1張.jpg")
        job = self.prepare()
        self.assertEqual((job["blockers"], job["facsimiles_retired"]), ([], [None]))
        self.assertNotIn("第1張.jpg", "".join(p["body"] for p in job["pages"]))
        for bad in ({"images/9.jpg": {"處理": "刪", "理由": "冇呢張"}}, {"images/1.jpg": {"處理": "留", "理由": "圖", "裁": [0, 0, 1, 1], "圖": [2, 2]}}):
            with self.assertRaises(PublicationError):
                self.prepare(書影=bad)

    def test_same_scan_is_not_placed_and_kept(self):
        with self.assertRaisesRegex(PublicationError, "會重複"):
            self.prepare(書影={"images/1.jpg": {"處理": "留", "理由": "插圖"}}, 加圖={"1": {"說明": "插圖"}})

    def test_half_converted_book_can_be_prepared_again(self):
        self.prepare()
        done = (self.root / "工作/main-01.wiki").read_text(encoding="utf-8")
        self.wiki.pages["書/下篇"], self.wiki.revs["書/下篇"] = done, 50
        flow._write_journal(self.root / "工作", title="書/下篇", state="完成", stage="main", revid=50, status="edited")
        self.wiki.pages["書"] = self.ROOT.replace("上篇末。", "上篇末。\n\n別人加一段。\n\n上篇末。")
        job = self.prepare()
        self.assertEqual([m["finished"] for m in job["mains"]], [False, True])
        self.assertEqual(job["blockers"], ["主頁現版同上次館稿有出入"])
        self.wiki.revs["書/下篇"] = 51
        with self.assertRaisesRegex(PublicationError, "已經有嵌入"):
            self.prepare()

if __name__ == "__main__":
    unittest.main()
