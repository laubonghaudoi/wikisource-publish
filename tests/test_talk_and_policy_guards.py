"""Tests for talk-page safety guards and Wikisource:繁简处理 compliance."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mediawiki_client import MediaWikiClient, TalkPageGuardError  # noqa: E402
from publisher.workflow import assemble_publication  # noqa: E402


class TalkPageAndPolicyGuardTests(unittest.TestCase):
    def _mock_client(self, before_page: dict) -> MediaWikiClient:
        client = MediaWikiClient("https://zh.wikisource.org/w/api.php", username="WikiAcct@bot", password="x")
        client._authenticated_name = "WikiAcct"
        client._csrf = "token+\\"
        client._ensure_auth = mock.MagicMock()
        client.page = mock.MagicMock(return_value=before_page)
        client.request = mock.MagicMock(
            return_value={
                "edit": {
                    "result": "Success",
                    "title": before_page["title"],
                    "pageid": before_page["pageid"] or 99,
                    "newrevid": 200,
                    "newtimestamp": "2026-11-22T23:30:00Z",
                }
            }
        )
        return client

    def test_published_wikitext_omits_nocontentconvert(self):
        job = {
            "title": "測試古籍",
            "metadata": {
                "author": "佚名",
                "year": 1914,
                "license_wikisource": "{{PD-anon-expired}}",
                "license_commons": "{{PD-scan|PD-China-1996}}",
            },
            "pdf": {"filename": "Test.pdf"},
            "categories": ["[[Category:1914年]]"],
        }
        wikitext = assemble_publication(job, "== 第一章 ==\n\n正文內容。\n")
        self.assertNotIn("__NOCONTENTCONVERT__", wikitext)
        self.assertTrue(wikitext.startswith("{{header\n"))

    def test_blocks_redirecting_non_empty_talk_page(self):
        before = {
            "title": "Talk:測試頁",
            "pageid": 10,
            "revid": 100,
            "timestamp": "2026-01-01T00:00:00Z",
            "url": "https://zh.wikisource.org/wiki/Talk:測試頁",
            "missing": False,
            "content": "{{Textinfo|contributors=[[User:Alice|Alice]]}}\n==待改進==\n請校對。--Alice",
        }
        client = self._mock_client(before)
        with self.assertRaises(TalkPageGuardError) as ctx:
            client.edit("Talk:測試頁", "#REDIRECT [[Talk:總頁]]", "重定向")
        self.assertEqual(ctx.exception.code, "talk-redirect-blocked")
        client.request.assert_not_called()

    def test_blocks_overwriting_existing_talk_comment(self):
        before = {
            "title": "Talk:測試頁",
            "pageid": 10,
            "revid": 100,
            "timestamp": "2026-01-01T00:00:00Z",
            "url": "https://zh.wikisource.org/wiki/Talk:測試頁",
            "missing": False,
            "content": "==待改進==\n校對繁簡 [[User:Alice|Alice]] 2026年1月1日",
        }
        client = self._mock_client(before)
        with self.assertRaises(TalkPageGuardError) as ctx:
            client.edit("Talk:測試頁", "== 新說明 ==\n已重整。~~~~", "更新說明")
        self.assertEqual(ctx.exception.code, "talk-overwrite-blocked")
        client.request.assert_not_called()

    def test_blocks_unsigned_talk_page_comment(self):
        before = {
            "title": "Talk:測試頁",
            "pageid": 10,
            "revid": 100,
            "timestamp": "2026-01-01T00:00:00Z",
            "url": "https://zh.wikisource.org/wiki/Talk:測試頁",
            "missing": False,
            "content": "==待改進==\n校對繁簡 [[User:Alice|Alice]]",
        }
        client = self._mock_client(before)
        new_text = before["content"] + "\n\n== 補充說明 ==\n已完成校勘。"
        with self.assertRaises(TalkPageGuardError) as ctx:
            client.edit("Talk:測試頁", new_text, "補充說明")
        self.assertEqual(ctx.exception.code, "talk-missing-signature")
        client.request.assert_not_called()

    def test_allows_in_place_signed_reply_preserving_all_prior_lines(self):
        before = {
            "title": "User talk:WikiAcct",
            "pageid": 11,
            "revid": 101,
            "timestamp": "2026-11-22T18:00:00Z",
            "url": "https://zh.wikisource.org/wiki/User_talk:WikiAcct",
            "missing": False,
            "content": "== 問題一 ==\n請留意。[[User:Bob|Bob]]\n\n== 問題二 ==\n謝謝。[[User:Carol|Carol]]",
        }
        client = self._mock_client(before)
        new_text = (
            "== 問題一 ==\n請留意。[[User:Bob|Bob]]\n:謝謝提醒，已調整。~~~~\n\n"
            "== 問題二 ==\n謝謝。[[User:Carol|Carol]]\n:收到，感謝！~~~~"
        )
        res = client.edit("User talk:WikiAcct", new_text, "回覆留言")
        self.assertEqual(res["status"], "edited")
        client.request.assert_called_once()

    def test_allows_pure_textinfo_creation_without_signature(self):
        before = {
            "title": "Talk:新書",
            "pageid": None,
            "revid": None,
            "timestamp": None,
            "url": "https://zh.wikisource.org/wiki/Talk:新書",
            "missing": True,
            "content": "",
        }
        client = self._mock_client(before)
        textinfo = "{{Textinfo\n|edition= 1914年版\n|contributors= [[User:WikiAcct|WikiAcct]]\n}}"
        res = client.edit("Talk:新書", textinfo, "建立版本資訊", create_only=True)
        self.assertEqual(res["status"], "created")

    def test_append_talk_section_requires_signature_and_uses_section_new(self):
        before = {
            "title": "Talk:測試頁",
            "pageid": 10,
            "revid": 100,
            "timestamp": "2026-01-01T00:00:00Z",
            "url": "https://zh.wikisource.org/wiki/Talk:測試頁",
            "missing": False,
            "content": "==舊節==\n舊留言",
        }
        client = self._mock_client(before)
        with self.assertRaises(TalkPageGuardError):
            client.append_talk_section("Talk:測試頁", "校勘說明", "沒有簽名")
        res = client.append_talk_section("Talk:測試頁", "校勘說明", "說明內容。~~~~")
        self.assertEqual(res["status"], "appended")
        sent = client.request.call_args[0][0]
        self.assertEqual(sent["section"], "new")
        self.assertEqual(sent["sectiontitle"], "校勘說明")


if __name__ == "__main__":
    unittest.main()
