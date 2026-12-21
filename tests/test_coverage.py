"""Whole-edition tests. No network or live credentials."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_publish_workflow import fixture_pdf, workflow
from publisher.coverage import prepare_coverage, recheck


class EditionTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.work = self.root / "edition"
        self.work.mkdir()
        self.source = self.root / "source.md"
        self.md = self.root / "candidate.md"
        self.pdf = self.root / "scan.pdf"
        self.review = self.root / "review.json"
        fixture_pdf(self.pdf, 89)
        self.pages = ["封面", "", "遺囑", "## 序\n\n粵省烟禁", "續序\n\n溫鐘聲識", "## 凡例"]
        self.pages += [f"正文第 {n} 張" for n in range(7, 86)]
        self.pages += ["印行", "承印", "", ""]
        self.args = argparse.Namespace(review=self.review, source_markdown=self.source, source_pdf=self.pdf)
        self.update()

    def update(self):
        self.body = "\n\n".join(f"<!-- scan {n} -->\n{p}" for n, p in enumerate(self.pages, 1))
        self.source.write_text(self.body)
        self.md.write_text(self.body)
        self.proof = {"pdf_sha256": workflow.digest(self.pdf), "markdown_sha256": workflow.digest(self.source),
                      "pages": {str(n): {"kind": "text" if p else "blank", "evidence": f"對過第 {n} 張。"}
                                for n, p in enumerate(self.pages, 1)}}
        self.review.write_text(json.dumps(self.proof))

    def check(self, meta=None):
        return prepare_coverage(self.args, workflow.file_record(self.pdf), self.md, "書名", meta or {}, self.work)

    def test_89_page_case_rejects_selected_pages(self):
        self.md.write_text("\n\n".join(self.pages[5:85]))
        with self.assertRaises(workflow.PublicationError):
            self.check()
        self.assertIn("第 4 頁", (self.work / "coverage.md").read_text())
        self.assertIn("第 87 頁", (self.work / "coverage.md").read_text())

    def test_markers_alone_cannot_hide_removed_text(self):
        for original in ("## 序", "粵省烟禁", "溫鐘聲識", "印行"):
            with self.subTest(removed=original):
                self.md.write_text(self.body.replace(original, ""))
                with self.assertRaises(workflow.PublicationError):
                    self.check()

    def test_previous_selection_note_is_not_a_whole_edition(self):
        self.check({"notes": "原書收整篇七篇、節錄八篇，依印本全錄。"})
        self.check({"notes": "底本缺原卷首。文字只錄一次，重複掃描另附原圖。"})
        for note in ("本頁只收中文。", "卷首總理遺像、遺囑及溫鐘聲序未收。",
                     "據外交部白皮書，錄中文部分。", "卷首重印序（掃描第 7–8 頁）未錄。"):
            with self.subTest(note=note), self.assertRaises(workflow.PublicationError):
                self.check({"notes": note})

    def test_foreign_text_tables_and_notes(self):
        self.pages[10] = "Статья 1\n\n第一條[^1]\n\n[^1]: 原註\n\n|A|B|\n|---|---|\n|甲|乙|"
        self.update()
        self.check()
        for unit in ("Статья 1", "原註", "|甲|乙|"):
            self.md.write_text(self.body.replace(unit, ""))
            with self.assertRaises(workflow.PublicationError):
                self.check()

    def test_empty_page_needs_confirmation(self):
        self.proof["pages"]["2"]["kind"] = "text"
        self.review.write_text(json.dumps(self.proof))
        with self.assertRaises(workflow.PublicationError):
            self.check()

    def test_missing_leaf_needs_public_note_and_record(self):
        self.pages[1] = "原書缺頁"
        self.update()
        self.proof["pages"]["2"]["kind"] = "missing"
        self.review.write_text(json.dumps(self.proof))
        with self.assertRaises(workflow.PublicationError):
            self.check({"notes": "底本缺印頁一。"})
        self.proof["missing_in_source"] = "印頁一"
        self.review.write_text(json.dumps(self.proof))
        with self.assertRaises(workflow.PublicationError):
            self.check()
        self.check({"notes": "底本缺印頁一。"})

    def test_catalogue_requires_reviewed_primary(self):
        path = self.root / "記錄.yaml"
        item = {"sha256": self.proof["pdf_sha256"], "pages": 89}
        primary = {"primary": True, "file": self.source.name, "from": item["sha256"]}
        for level in ("unchecked", "machine", None, "proofread", "reviewed"):
            data = {"id": self.root.name, "items": [item], "texts": [dict(primary, level=level)]}
            path.write_text(json.dumps(data))
            with self.subTest(level=level):
                if level in ("reviewed", "proofread"):
                    self.check()
                else:
                    with self.assertRaises(workflow.PublicationError):
                        self.check()

    def test_spoofed_or_unknown_markers(self):
        for marker in ("unknown", "3", "47", "04"):
            self.source.write_text(self.body.replace("scan 4 ", f"scan {marker} "))
            self.proof["markdown_sha256"] = workflow.digest(self.source)
            self.review.write_text(json.dumps(self.proof))
            with self.assertRaises(workflow.PublicationError):
                self.check()

    def test_supplement_for_illegible_print(self):
        self.pages[45] = "一□六"
        self.update()
        with self.assertRaises(workflow.PublicationError):
            self.check()
        self.proof["pages"]["46"]["facsimile"] = True
        self.review.write_text(json.dumps(self.proof))
        self.assertEqual(self.check()["supplement"], [46])

    def test_never_logs_in_when_review_missing_or_modified(self):
        proof = self.check()
        job = {"title":"書名", "pdf":workflow.file_record(self.pdf), "markdown":workflow.file_record(self.md),
               "metadata":{}, "coverage":proof, "schema_version":2}
        recheck(self.work, job)
        self.review.write_text("{}")
        with patch.object(workflow, "clients") as clients:
            for version in (2, 1):
                workflow.save_job(self.work, dict(job, schema_version=version))
                with self.assertRaises(workflow.PublicationError):
                    workflow.publish(argparse.Namespace(workdir=self.work))
            clients.assert_not_called()

    def test_split_cannot_skip_duplicate_or_reorder(self):
        parts = self.body.split("\n\n<!-- scan 5 -->")
        sub = self.root / "child.md"
        self.md.write_text(parts[0])
        sub.write_text("<!-- scan 5 -->" + parts[1])
        self.proof["parts"] = [{"title":"書名","markdown":"candidate.md","workdir":"edition"},
                               {"title":"書名/甲","markdown":"child.md","workdir":"second"}]
        self.review.write_text(json.dumps(self.proof))
        meta = {"subpages":[{"page":"/甲","label":"甲"}]}
        self.check(meta)
        rows = json.loads((self.work / "coverage.json").read_text())["pages"]
        self.assertEqual(rows[3]["targets"], ["書名"])
        self.assertEqual(rows[4]["targets"], ["書名/甲"])
        for changed in ("", self.body, parts[0]):
            sub.write_text(changed)
            with self.assertRaises(workflow.PublicationError):
                self.check(meta)

    def test_catalogue_primary_is_independent(self):
        path = self.root / "記錄.yaml"
        primary = {"primary": True, "file":"source.md", "from":workflow.digest(self.pdf), "level":"proofread"}
        base = {"id":self.root.name, "texts":[primary], "items":[{"pages":89, "sha256":workflow.digest(self.pdf)}]}
        path.write_text(json.dumps(base))
        job = {"title":"書名", "pdf":workflow.file_record(self.pdf), "markdown":workflow.file_record(self.md),
               "metadata":{}, "coverage":self.check(), "schema_version":2}
        base["note"] = "已完成網上驗收。"
        path.write_text(json.dumps(base))
        recheck(self.work, job)
        primary["coverage"] = {"scope":"selected-pages", "partial_pages":[1]}
        path.write_text(json.dumps(base))
        with self.assertRaises(workflow.PublicationError):
            recheck(self.work, job)
        with self.assertRaises(workflow.PublicationError):
            self.check()
        del primary["coverage"]
        base["items"][0]["missing_pages"] = "原書開頭十頁"
        path.write_text(json.dumps(base))
        with self.assertRaises(workflow.PublicationError):
            self.check()
        self.proof["missing_in_source"] = "原書開頭十頁"
        self.review.write_text(json.dumps(self.proof))
        with self.assertRaises(workflow.PublicationError):
            self.check({"notes":"民國印本。"})
        self.check({"notes":"原書開頭十頁缺。"})
        primary["level"] = "machine"
        path.write_text(json.dumps(base))
        with self.assertRaises(workflow.PublicationError):
            self.check({"notes":"原書開頭十頁缺。"})

    def test_misplaced_picture(self):
        from PIL import Image
        Image.new("RGB", (10,10)).save(self.root / "figure.png")
        self.pages[1] = "![序前肖像](figure.png)"
        self.update()
        self.proof["pages"]["2"]["kind"] = "image"
        self.review.write_text(json.dumps(self.proof))
        self.check({"image_scan_pages":{"figure.png":2}})
        for n in (0,3,90):
            with self.assertRaises(workflow.PublicationError):
                self.check({"image_scan_pages":{"figure.png":n}})

    def test_verified_reverse_order(self):
        from publisher.coverage import reading_body
        self.pages[6:9] = ["ment", "Govern-", "Other language"]
        self.update()
        order = list(range(1, 90))
        order[6:9] = [9, 8, 7]
        self.proof.update(reading_order=order, reading_order_evidence="第七至九張係倒裝印本。",
                          reading_order_joins={"7":""})
        chunks = {n: "\n\n" + s for n,s in enumerate(self.pages,1)}
        body = reading_body(chunks, self.proof)
        self.source.write_text("".join(f"<!-- scan {n} -->{s}" for n,s in chunks.items()))
        self.proof["markdown_sha256"] = workflow.digest(self.source)
        self.md.write_text(body)
        self.review.write_text(json.dumps(self.proof))
        self.check()
        for k, v in (("reading_order_joins", {"7":"omit"}), ("reading_order", order[:-1]),
                     ("reading_order_evidence", ""), ("reading_order", order[:-1] + [1])):
            self.review.write_text(json.dumps({**self.proof, k:v}))
            with self.assertRaises(workflow.PublicationError):
                self.check()

    def test_old_package_cannot_publish(self):
        workflow.save_job(self.work, {"schema_version":1})
        with patch.object(workflow, "clients") as clients:
            with self.assertRaisesRegex(workflow.PublicationError, "舊版"):
                workflow.publish(argparse.Namespace(workdir=self.work))
            clients.assert_not_called()
