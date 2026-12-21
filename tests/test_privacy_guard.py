"""Tests for outbound Wikimedia privacy guard across client and publish workflow."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mediawiki_client import MediaWikiClient, PrivacyGuardError  # noqa: E402
from privacy_guard import BLOCKLIST_ENV, PrivacyViolationError, check_outbound_text  # noqa: E402
from publisher.models import PublicationError  # noqa: E402
from publisher.workflow import _assert_outbound_privacy  # noqa: E402


class PrivacyGuardUnitTests(unittest.TestCase):
    def test_blocks_local_home_paths(self):
        for sample in (
            "見 /home/alice123/project/file.md",
            "Path: /Users/bobsmith/Documents/book.pdf",
            r"C:\Users\charlie99\Desktop\draft.txt",
        ):
            with self.assertRaises(PrivacyViolationError) as ctx:
                check_outbound_text(sample, field="text", blocklist_path="/nonexistent/blocklist")
            self.assertEqual(ctx.exception.reason, "local-home-path")

    def test_blocks_local_os_username_including_cjk_adjacent_and_urls(self):
        with mock.patch("privacy_guard._local_os_usernames", return_value={"secretlocal99"}):
            for sample in (
                "|contributors= [[User:Alice|Alice]]、SecretLocal99（經 [[Special:Contributions/WikiBot|WikiBot]] 提交）",
                "見 https://github.com/secretlocal99/repo/issues/18",
                "User:secretlocal99",
            ):
                with self.assertRaises(PrivacyViolationError) as ctx:
                    check_outbound_text(
                        sample,
                        field="text",
                        allowed_wiki_user="WikiBot@botpass",
                        blocklist_path="/nonexistent/blocklist",
                    )
                self.assertEqual(ctx.exception.reason, "local-os-username")
                self.assertNotIn("secretlocal99", str(ctx.exception).casefold())

    def test_allows_matching_authenticated_wiki_user_when_not_in_blocklist(self):
        with mock.patch("privacy_guard._local_os_usernames", return_value={"samehandle99"}):
            check_outbound_text(
                "[[User:SameHandle99|SameHandle99]]",
                field="text",
                allowed_wiki_user="SameHandle99@publish",
                blocklist_path="/nonexistent/blocklist",
            )

    def test_private_blocklist_blocks_unconditionally_without_echoing_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl = Path(tmp) / "privacy-blocklist.txt"
            bl.write_text("# private handles\nOffWikiAlias42\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {BLOCKLIST_ENV: str(bl)}):
                with self.assertRaises(PrivacyViolationError) as ctx:
                    check_outbound_text(
                        "整理者：offwikialias42",
                        field="metadata.notes",
                        allowed_wiki_user="OffWikiAlias42@bot",
                    )
                self.assertEqual(ctx.exception.reason, "private-blocklist")
                self.assertNotIn("offwikialias42", str(ctx.exception).casefold())

    def test_blocks_offwiki_forge_urls_in_summaries_and_notes(self):
        for url in (
            "擴充條目（見 https://github.com/exampleorg/repo/issues/9 ）",
            "同步自 https://huggingface.co/spaces/exampleorg/catalog",
        ):
            with self.assertRaises(PrivacyViolationError) as ctx:
                check_outbound_text(
                    url,
                    field="summary",
                    disallow_forge_urls=True,
                    blocklist_path="/nonexistent/blocklist",
                )
            self.assertEqual(ctx.exception.reason, "offwiki-forge-url")

    def test_mediawiki_client_edit_and_upload_abort_before_any_http_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl = Path(tmp) / "privacy-blocklist.txt"
            bl.write_text("HiddenHandle77\n", encoding="utf-8")
            sample_file = Path(tmp) / "plate.png"
            sample_file.write_bytes(b"png-bytes")

            client = MediaWikiClient("https://zh.wikisource.org/w/api.php", username="WikiAcct@bot", password="x")
            with mock.patch.dict(os.environ, {BLOCKLIST_ENV: str(bl)}), mock.patch.object(
                client, "_ensure_auth", side_effect=AssertionError("Must not authenticate when blocked")
            ):
                with self.assertRaises(PrivacyGuardError) as edit_ctx:
                    client.edit("Talk:Test", "署名：HiddenHandle77", "更新")
                self.assertEqual(edit_ctx.exception.code, "privacy-blocked")

                with self.assertRaises(PrivacyGuardError) as sum_ctx:
                    client.edit("Test", "乾淨正文", "見 https://github.com/org/repo/issues/1")
                self.assertEqual(sum_ctx.exception.code, "privacy-blocked")

                with self.assertRaises(PrivacyGuardError) as up_ctx:
                    client.upload(sample_file, "Test.png", "來源：HiddenHandle77", "上載圖版")
                self.assertEqual(up_ctx.exception.code, "privacy-blocked")

    def test_workflow_privacy_check_raises_publication_error(self):
        job = {
            "title": "測試書目",
            "metadata": {
                "author": "佚名",
                "year": 1914,
                "notes": "參考 https://github.com/exampleorg/project/issues/21",
                "license_commons": "{{PD-scan|PD-China-1996}}",
                "license_wikisource": "{{PD-anon-expired}}",
            },
            "pdf": {"filename": "Test.pdf", "status": "reused"},
            "images": [],
        }
        with self.assertRaises(PublicationError):
            _assert_outbound_privacy(job, "正文內容", "建立全文", allowed_wiki_user="WikiAcct@bot")


if __name__ == "__main__":
    unittest.main()
