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
from publisher.page_site import (contents, crop, embed, headings, images, index_text, pagelist, page_text,  # noqa: E402
                                 parse_page, rebuild_main, runs_of, same_page, seams, simulate)
from publisher.page_split import PageSplitError, finish, partition, reorder, split_book  # noqa: E402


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
        self.assertEqual(embed("書.pdf", [1, 2], (), "", "卷首"), '<pages index="書.pdf" from="1" to="2" tosection="卷首" />')
        self.assertEqual(embed("書.pdf", [2], (), "下", "下"), '<pages index="書.pdf" from="2" to="2" onlysection="下" />')

    def test_page_start_needs_no_section(self):
        result = split_book("<!-- scan 1 -->\n甲。<!-- scan 2 -->\n\n## 第二章\n\n丙。\n", {})
        texts = partition(result, [self.parts[0], dict(self.parts[1], inside=False)])
        self.assertEqual(texts, ["甲。\n", "== 第二章 ==\n\n丙。\n"])
        self.assertNotIn("section", result["pages"][1]["body"])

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
        self.assertEqual(embed("書.pdf", order), '<pages index="書.pdf" from="1" to="1" />\n\n<div class="prp-pages-output" lang="zh-Hant">\n{{Page:書.pdf/3}}{{Page:書.pdf/2}}\n</div>')
        text = simulate(result["pages"], "書.pdf", order)
        self.assertIn("English one&#32;two ends.", text)
        self.assertEqual(seams(result["pages"], order), [])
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
        self.assertEqual([(r[0], r[-1]) for r in runs_of(list(range(1, 1203)))], [(1, 1000), (1001, 1202)])
        self.assertEqual(embed("書.pdf", [1, 2, 3], [2]), '<pages index="書.pdf" from="1" to="3" exclude="2" />')
        self.assertEqual(embed("書.pdf", [1, 4, 2], [2]),
                         '<pages index="書.pdf" from="1" to="1" />\n\n<pages index="書.pdf" from="4" to="4" />')
        hidden = dict(self.page, body="重出", excluded=True)
        self.assertNotIn("重出", simulate([self.page, hidden], "書.pdf", [1, 2]))

    def test_run_boundary_inside_a_paragraph_is_reported(self):
        pages = cut("<!-- scan 1 -->\n甲乙<!-- scan 2 -->丙丁<!-- scan 3 -->\n\n戊\n")
        self.assertEqual(seams(pages, [1, 3, 2]), [2])
        self.assertEqual(seams(pages, [1, 2, 3]), [])
        self.assertEqual(simulate(pages, "書.pdf", [1, 3, 2]).count("prp-pages-output"), 2)
        pages = cut("<!-- scan 1 -->\n甲。<!-- scan 2 --><!-- scan 3 -->\n\n乙\n")
        pages[1].update(body="重出", excluded=True)
        self.assertEqual(seams(pages, [1, 3, 2]), [])

    def test_crop_box(self):
        text = crop("書.pdf", 5, [100, 50, 300, 250], [500, 700], "某|照", 400, 900)
        for line in ("|bSize = 900", "|cWidth = 360", "|oTop = 90", "|oLeft = 180", "|Page = 5", "|Alt = 某 照"):
            self.assertIn(line + "\n", text)
        self.assertEqual(images(text), [("書.pdf", 5, "某 照")])
        with self.assertRaises(PublicationError):
            crop("書.pdf", 5, [300, 50, 100, 250], [500, 700], "", 400, 900)

    def test_reordered_source_pages(self):
        self.assertEqual(runs_of([1, 3, 4, 5, 2]), [[1], [3, 4, 5], [2]])
        self.assertEqual(runs_of([1, 2, 3, 6, 5, 4]), [[1, 2, 3], [6, 5, 4]])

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
        self.assertEqual(contents("== 甲 ==\n"), "")
        self.assertIn("\n* [[#乙|乙]]\n* [[#甲|甲]]\n** [[#丙|丙]]\n", contents("=== 乙 ===\n\n== 甲 ==\n\n=== 丙 ===\n"))
        self.assertIn("flow-root}}\n* [[#甲|甲]]\n** [[#乙|乙]]\n{{", contents("== 甲 ==\n\n=== 乙 ===\n"))

    live = ("{{header\n | title = 書\n | notes = 見{{tl|x}}。\n}}\n\n[[File:書.pdf|thumb|書原文掃描]]\n\n甲。\n\n== 題 ==\n\n乙。\n\n"
            "[[File:書.pdf|page=2|frameless|480px|alt=第2張原圖|第2張原圖]]\n\n本文\n{{PD-old}}\n\n[[Category:書]]")
    whole = "{{center|{{x-larger|書}}}}\n\n甲。\n\n== 題 ==\n\n乙。\n"

    def test_main_page_keeps_everything_but_the_text(self):
        result = rebuild_main(self.live, self.whole, "書.pdf", [1, 2], "書")
        self.assertEqual(result["differences"], [])
        self.assertTrue(result["robot_added"])
        self.assertIn('}}\n{{robot made}}\n\n[[File:書.pdf|thumb|書原文掃描]]\n\n本書文字嵌入自[[Index:書.pdf|逐頁校對頁]]，歡迎對照掃描修訂。\n\n<pages index="書.pdf" from="1" to="2" />', result["text"])
        self.assertTrue(result["text"].endswith("本文\n{{PD-old}}\n\n[[Category:書]]"))
        self.assertNotIn("甲。", result["text"])
        again = rebuild_main(self.live.replace("}}\n\n[[File", "}}\n{{Robot made}}\n\n[[File", 1), self.whole, "書.pdf", [1, 2], "書")
        self.assertFalse(again["robot_added"])

    def changed(self, old, new):
        self.assertIn(old, self.live)
        return rebuild_main(self.live.replace(old, new, 1), self.whole, "書.pdf", [1, 2], "書")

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


class PublishTests(unittest.TestCase):
    def setUp(self):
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
                                    first="", last="", base_revision=5, contents="")],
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

    def test_interval_counts_from_the_attempt_when_the_run_is_killed(self):
        wiki = FakeWiki(pages={"Index:書.pdf": "索引"})
        with mock.patch.object(flow, "STAMPS", self.work / "stamps"), mock.patch.object(flow.time, "time", return_value=500.0):
            with flow.paced("某用戶", 62) as stamp:
                stamp()
                written = [f.read_text() for f in (self.work / "stamps").glob("write-*")]
        self.assertEqual(written, ["500.0"])
        self.assertEqual(self.run_stage(wiki, "pages", limit=1, gap=float("nan"))["gap"], flow.SLOW)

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

    def verify(self, wiki, main):
        class Parser(FakeWiki):
            def request(self, params, post=False):
                return {"parse": {"text": main, "revid": 9}} if params.get("action") == "parse" else super().request(params, post)

            def parse(self, text, title):
                return {"html": re.sub(r"<span>.*?</span>", "", text) if "prp-pages-output" in text else f"<p>{text}</p>"}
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

    def test_paragraph_comparison_sees_merged_paragraphs(self):
        self.assertNotEqual(flow.paragraphs("<p>甲</p><p>乙</p>"), flow.paragraphs("<p>甲乙</p>"))
        self.assertEqual(flow.paragraphs('<div class="prp-pages-output"><p>甲\n</p><div class="wst-nop"></div><p>乙</p></div>'), ["甲", "乙"])

    def test_leak_detection(self):
        self.assertEqual(flow.leaks("<p>甲</p>"), [])
        self.assertTrue(flow.leaks("<p>== 題 ==</p>"))
        self.assertTrue(flow.leaks("<p>|- 甲</p>"))


if __name__ == "__main__":
    unittest.main()
