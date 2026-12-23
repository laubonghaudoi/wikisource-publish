"""New books: layout rules for the main page, and the page-by-page builder (offline)."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import wikisource_newbook as book  # noqa: E402
import wikisource_publish as cli  # noqa: E402
from publisher.main_layout import RULES, explain, layout_problems  # noqa: E402

GOOD = "{{header\n | title = 書\n | notes = 底本見[[:File:書.pdf|原書掃描]]，逐頁校對見[[Index:書.pdf|索引頁]]。\n}}\n{{robot made}}\n\n[[File:書.pdf|thumb|書原文掃描]]\n\n%s\n\n{{PD-old}}"


class Layout(unittest.TestCase):
    def test_direct_and_template_embedding_pass(self):
        for body in ("{{Page:書.pdf/1}}{{Page:書.pdf/2}}", "{{transclude pages|書.pdf|1|2}}", "{{#section:Page:書.pdf/1|下}}"):
            self.assertEqual(layout_problems(GOOD % body, 3, 3), [], body)

    def test_each_past_mistake_is_named(self):
        good = GOOD % "{{Page:書.pdf/1}}"
        cases = {
            "pages_tag": GOOD % '<pages index="書.pdf" from="1" to="2" />',
            "green_toc": good.replace("[[File:", "{{Auxiliary Table of Contents/s|style=x}}\n* [[#一|一]]\n{{Auxiliary Table of Contents/e}}\n[[File:", 1),
            "no_scan": good.replace("[[File:書.pdf|thumb|書原文掃描]]", ""),
            "bare_index": good.replace("[[Index:書.pdf|索引頁]]", "[[Index:書.pdf]]"),
            "pasted_text": GOOD % "全書文字直接貼上。",
            "no_robot": good.replace("{{robot made}}", ""),
        }
        for name, text in cases.items():
            self.assertEqual(layout_problems(text), [name])
        self.assertEqual(layout_problems(good, 0, 42), ["sidebar"])
        self.assertEqual(set(cases) | {"sidebar"}, set(RULES))
        self.assertIn("左邊欄", explain(["green_toc"]))

    def test_an_image_inside_the_text_is_not_the_scan_link(self):
        text = (GOOD % "{{Page:書.pdf/1}}[[File:圖.jpg|thumb|插圖]]").replace("[[File:書.pdf|thumb|書原文掃描]]", "")
        self.assertEqual(layout_problems(text), ["no_scan"])


class Builder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        (self.work / "proof").mkdir()

    def make(self, texts, **extra):
        for n, text in enumerate(texts, 1):
            (self.work / f"proof/{n:03d}.md").write_text(text, encoding="utf-8")
        data = {"id": "T", "file": "書.pdf", "first": 1, "last": len(texts), "title": "書", "license": "{{PD-old}}", "categories": ["清朝"],
                "header": {"title": "書", "notes": "原刻無標點。底本見[[Index:書.pdf]]。"}, **extra}
        (self.work / "book.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return book.load(self.work)

    def test_main_page_follows_every_rule(self):
        text = book.main_text(self.make(["## 一\n\n甲", "@@CONT@@\n乙"]))
        self.assertEqual(layout_problems(text), [])
        self.assertIn("{{transclude pages|書.pdf|1|2}}", text)
        self.assertIn("[[File:書.pdf|thumb|書原文掃描]]", text)
        self.assertIn("底本見[[:File:書.pdf|原書掃描]]，逐頁校對見[[Index:書.pdf|索引頁]]。", text)

    def test_tables_lists_and_dotted_contents_are_embedded_page_by_page(self):
        self.assertIn("{{Page:書.pdf/1}}", book.main_text(self.make(["第一章……一", "乙"], dotted_toc=[1])))

    def test_long_books_are_embedded_page_by_page_and_sentences_stay_joined(self):
        text = book.main_text(self.make(["## 一\n\n甲"] + ["@@CONT@@\n乙"] * 300))
        self.assertEqual(text.count("{{Page:書.pdf/"), 301)
        self.assertNotIn("transclude pages", text)
        self.assertRegex(text, r"num=1\}\}</span>\n\{\{Page:書\.pdf/1\}\}<span>")
        self.assertEqual(layout_problems(text), [])

    def test_reversed_book_shows_the_first_page_read(self):
        text = book.main_text(self.make(["一", "二", "三"], reversed=True))
        self.assertIn("|reversed=yes}}", text)
        self.assertIn("[[File:書.pdf|page=3|thumb|", text)

    def test_a_bad_layout_is_never_written(self):
        b = self.make(["甲"])
        with patch.object(book, "main_text", return_value='{{robot made}}<pages index="書.pdf" from="1" to="1" />'), patch.object(book, "clients", side_effect=AssertionError("唔應該登入")):
            with self.assertRaises(SystemExit) as stop:
                book.cmd_main(b)
        self.assertIn("版面唔合規", str(stop.exception))


class OtherEditors(unittest.TestCase):
    def test_line_breaks_by_someone_else_are_kept_but_changed_words_are_not_waved_through(self):
        ours = "<noinclude>x</noinclude>巡橅東峰汪公巡按龍洲李公"
        self.assertTrue(book.layout_only_edit(ours, ours.replace("巡按", "\n\n巡按"), "別人", "我"))
        self.assertFalse(book.layout_only_edit(ours, ours.replace("橅", "撫"), "別人", "我"))
        self.assertFalse(book.layout_only_edit(ours, ours.replace("巡按", "\n巡按"), "我", "我"))
        self.assertFalse(book.layout_only_edit(ours, ours.replace("巡按", "\n巡按"), None, "我"))


class OldCommand(unittest.TestCase):
    def test_pasting_the_whole_text_needs_a_human_proofread_statement(self):
        out = io.StringIO()
        with patch.object(cli._workflow, "publish", side_effect=AssertionError("唔應該寫入")), patch.object(sys, "argv", ["x", "publish", "--workdir", "w"]), redirect_stdout(out):
            self.assertEqual(cli.main(), 1)
        self.assertEqual(json.loads(out.getvalue())["error_type"], "DirectTextRefused")


if __name__ == "__main__":
    unittest.main()
