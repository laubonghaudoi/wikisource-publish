"""Coverage guards for legacy transclusions and PDFs with different wrappers."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from publisher.equivalent import compare_scans
from publisher.models import PublicationError, file_record
from publisher.transclusion import reconnect, versions


class TransclusionTests(unittest.TestCase):
    def setUp(self):
        self.scans = [dict(scan=n, kind="image" if n==3 else "text", facsimile=n in (2,3))
                      for n in range(1,6)]
        self.base = '序\n<pages index="書.pdf" from="1" to="2" />\n{{PD}}'

    def test_append_without_overwriting(self):
        result, end = reconnect(self.base, "書.pdf", self.scans)
        self.assertEqual(end, 2)
        self.assertTrue(result.startswith(self.base.split("\n{{PD}}")[0]))
        self.assertTrue(result.endswith("\n{{PD}}"))
        self.assertIn('from="4" to="5"',result)
        for n in (2,3):
            self.assertEqual(result.count(f"page={n}|"),1)

    def test_stop_on_gap_repeated_scan_or_unexpected_file(self):
        for base in (self.base.replace('1','2'), self.base.replace('2','5'),
                     self.base.replace("書.pdf","別本.pdf"), self.base*2,
                     self.base+'<pages index="書.pdf" from="4" to="4" />',
                     self.base.replace('from','include')):
            with self.subTest(base=base), self.assertRaises(PublicationError):
                reconnect(base,"書.pdf",self.scans)
        with self.assertRaises(PublicationError):
            reconnect(self.base,"書.pdf",self.scans[:2]+self.scans[3:])

    def test_lock_all_page_revisions_and_check_presence(self):
        wiki=Mock()
        wiki._pages.side_effect=lambda x:x
        pages=[dict(title=f'Page:書.pdf/{n}',revisions=[dict(revid=10+n, slots={
            'main':{'content':'<noinclude>書眉</noinclude>'+('' if n==3 else '正文')}})])
            for n in range(1,6)]
        wiki.request.return_value=pages
        expected={str(n):10+n for n in range(1,6)}
        versions(wiki,'書.pdf',self.scans,expected)
        with self.assertRaises(PublicationError):
            versions(wiki,'書.pdf',self.scans,{**expected,'3':400})
        pages[2]['revisions'][0]['slots']['main']['content']='遺漏文字'
        with self.assertRaises(PublicationError):
            versions(wiki,'書.pdf',self.scans,expected)
        wiki.edit.assert_not_called()


class IdenticalScansTests(unittest.TestCase):
    def test_all_pixels_and_nonblank_order_are_required(self):
        with tempfile.TemporaryDirectory() as temp:
            def save(name, colors):
                path=Path(temp)/name
                imgs=[Image.new("RGB",(200,300),c) for c in colors]
                imgs[0].save(path,format="PDF",save_all=True,append_images=imgs[1:])
                return file_record(path)
            a=save('a.pdf', ['red','blue'])
            b=save('b.pdf', ['red','blue'])
            c=save('c.pdf', ['blue','red'])
            changed=save('d.pdf', ['red','green'])
            book=save('book.pdf', ['red','green','blue','brown'])
            moved=save('moved.pdf', ['red','brown','green','blue'])
            order=[1,3,4,2]
            self.assertEqual(len(compare_scans(book,moved,order,4,back_cover=True)),4)
            with self.assertRaises(PublicationError):
                compare_scans(book,moved,order,4)
            with self.assertRaises(PublicationError):
                compare_scans(book,moved,[1,4,3,2],4,back_cover=True)
            with self.assertRaises(PublicationError):
                compare_scans(book,book,order,4,back_cover=True)
            self.assertEqual(len(compare_scans(a,b,[1,2],2)),2)
            for other,order in ((b,[1,1]),(b,[1]),(c,[2,1]),(changed,[1,2])):
                with self.assertRaises(PublicationError):
                    compare_scans(a,other,order,2)
