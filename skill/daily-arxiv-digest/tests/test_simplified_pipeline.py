"""Regressions from the October 1 preview; all network inputs are offline fixtures."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
import requests
from test_reliability import d
import review
import sources
from test_sources import RSS_ITEM, EMPTY_ATOM

UTC = timezone.utc
PAPER = {"arxiv_id": "2609.12345", "versioned_id": "2609.12345v1",
         "title": "A 2^4 Factorial Study", "abstract": "Synthetic recommendation experiment.",
         "pdf_url": "https://arxiv.org/pdf/2609.12345v1", "html_url": "https://arxiv.org/html/2609.12345v1"}


def pdf(directory, stamp="2609.12345v1", reference=False, title="A 24 Factorial Study"):
    path = directory / "2609.12345v1.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        if stamp:
            page.insert_text((40, 20), "arXiv:" + stamp + " [cs.IR] 30 Sep 2026")
        page.insert_text((72, 100), title)
        if reference:
            page.insert_text((72, 140), "References: arXiv:2609.12345v1")
        page.insert_textbox(pymupdf.Rect(72, 180, 550, 760),
                            "Synthetic recommendation experiment. University authors. " * 55, fontsize=10)
        doc.save(path)
    return path


class AnnouncementTests(unittest.TestCase):
    def test_build_date_is_not_batch_identity_or_coverage(self):
        newer_build = RSS_ITEM.replace(b"<lastBuildDate>Mon, 14 Sep", b"<lastBuildDate>Tue, 15 Sep")
        self.assertEqual(d.parse_rss(RSS_ITEM), d.parse_rss(newer_build))
        _, date, skipped = d.parse_rss(newer_build)
        coverage = d.announcement_coverage([{"announcement_at": date.isoformat(), "skipped_days": sorted(skipped), "papers": [{"versioned_id": "2609.00001v1"}]}],
            {"last_rss_batch": "2026-09-14T05:00:10Z"}, datetime(2026,9,14,0,tzinfo=UTC), datetime(2026,9,15,6,tzinfo=UTC))
        self.assertEqual("limited", coverage["status"])
        self.assertEqual("2026-09-14T05:00:00+00:00", coverage["rss_batch"])

    def test_missing_day_is_not_bridged_by_short_build_interval(self):
        _, date, skipped = d.parse_rss(RSS_ITEM)
        coverage = d.announcement_coverage([{"announcement_at": date.isoformat(), "skipped_days": sorted(skipped), "papers": [{"versioned_id": "2609.00001v1"}]}],
            {"last_rss_batch": "2026-09-10T23:59:00Z"}, datetime(2026,9,10,23,tzinfo=UTC), datetime(2026,9,14,6,tzinfo=UTC))
        self.assertEqual("limited", coverage["status"])
        self.assertIn("2026-09-11", coverage["missing_announcement_dates"])

    def test_announcement_date_uses_timezone_and_checks_mixed_batches(self):
        feed = RSS_ITEM.replace(b"Mon, 14 Sep 2026 05:00:00 +0000", b"Sun, 13 Sep 2026 23:30:00 -0400")
        self.assertEqual(datetime(2026,9,14,3,30,tzinfo=UTC), d.parse_rss(feed)[1])
        mixed = feed.replace(b"<channel>", b"<channel><pubDate>Tue, 15 Sep 2026 04:00:00 +0000</pubDate>")
        with self.assertRaisesRegex(ValueError, "one dated"):
            d.parse_rss(mixed)

    def test_repair_cannot_use_new_build_to_fill_missing_announcement(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); state=d.new_state()
            state['coverage_gaps']=[{'id':'gap','start':'2026-09-15T00:00:00Z','end':'2026-09-15T23:00:00Z','reason':'missing'}]
            d.atomic_write_json(root/'runtime/state.json',state)
            source=root/'rss.xml';source.write_bytes(RSS_ITEM.replace(b'<lastBuildDate>Mon, 14 Sep',b'<lastBuildDate>Tue, 15 Sep'))
            before=(root/'runtime/state.json').read_bytes()
            with self.assertRaisesRegex(ValueError,'2026-09-15'):
                d.repair_coverage(root,'gap',[source])
            self.assertEqual(before,(root/'runtime/state.json').read_bytes())


class SourceTests(unittest.TestCase):
    def test_own_version_accepts_superscript_title_but_rejects_wrong_version(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); path=pdf(root)
            self.assertEqual(path,d.ensure_pdf(PAPER,root))
            path.unlink();pdf(root,stamp='2609.12345v2')
            with self.assertRaisesRegex(ValueError,'version mismatch'):
                d.ensure_pdf(PAPER,root)

    def test_missing_stamp_with_other_first_page_requires_manual_identity(self):
        # A bibliography ID naming this version is not identity evidence either.
        for reference in (False,True):
            with self.subTest(reference=reference), tempfile.TemporaryDirectory() as td:
                root=Path(td);pdf(root,stamp=None,reference=reference,title="An Unrelated Survey of Graphs")
                with self.assertRaisesRegex(ValueError,'manual identity review'):
                    d.ensure_pdf(PAPER,root)

    def test_unstamped_author_pdf_matching_title_and_abstract_is_accepted(self):
        # arXiv does not stamp author-uploaded PDFs; bytes came from the exact-version URL.
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);path=pdf(root,stamp=None,title="A 2^4 Factorial Study")
            self.assertEqual(path,d.ensure_pdf(PAPER,root))
            self.assertEqual("exact_url_title_abstract",d.pdf_source(PAPER,root)["checks"]["identity_method"])
            with pymupdf.open(path) as doc:
                with self.assertRaises(review.IdentityReviewRequired):
                    review.pdf_identity(doc,{**PAPER,"abstract":""})  # title alone is not enough

    def test_extraction_is_reused_but_changed_bytes_invalidate_review(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);pdf(root)
            with patch.object(review,'extract_pdf_text',wraps=d.extract_pdf_text) as extract:
                d.pdf_source(PAPER,root)
                material=d.pdf_to_markdown(PAPER,root)
                self.assertEqual(1,extract.call_count)
            manifest=root/'manifest.json';d.atomic_write_json(manifest,material)
            d.approve_visual_review(manifest,'1','Inspected actual current source page and title.')
            approved=d.load_json(manifest,{})
            self.assertIsNotNone(d.reusable_materialization(manifest,PAPER))
            body=Path(approved['markdown_path']);body.write_text('changed derived text')
            self.assertIsNone(d.reusable_materialization(manifest,PAPER))
            with self.assertRaisesRegex(ValueError,'Source bytes changed'):
                d.approve_visual_review(manifest,'1','Cannot reuse an old inspection after mutation.')
            with patch.object(review,'extract_pdf_text',wraps=d.extract_pdf_text) as extract:
                d.pdf_to_markdown(PAPER,root)
                self.assertEqual(1,extract.call_count)
            # Even a still-readable PDF with the same ID has different review bytes.
            raw=root/'2609.12345v1.pdf';raw.write_bytes(raw.read_bytes()+b'\n% changed\n')
            self.assertIsNone(d.reusable_materialization(manifest,PAPER))

    def test_html_failure_is_recorded_and_pdf_fallback_remains_reviewable(self):
        with tempfile.TemporaryDirectory() as td:
            run=Path(td);directory=run/'papers'/PAPER['versioned_id'];directory.mkdir(parents=True);pdf(directory)
            d.atomic_write_json(run/'prepared.json',{'candidates':[PAPER]})
            d.atomic_write_json(run/'selected.json',{'paper_ids':[PAPER['versioned_id']]})
            with patch.object(review,'request_bytes',side_effect=RuntimeError('HTTP 404')):
                d.materialize(run/'prepared.json',Path(d.__file__).parent.parent,run/'selected.json')
            result=d.load_json(directory/'manifest.json',{})
            self.assertEqual('awaiting_visual_review',result['status'])
            self.assertIn('404',result['html_attempt']['error'])
            self.assertTrue(d.sources_unchanged(result))

    def test_assemble_rejects_changed_review_sources(self):
        from test_durable_runs import fixture_run
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);run,_,_,_=fixture_run(root)
            manifest=d.load_json(run/'papers/2609.00001v1/manifest.json',{})
            Path(manifest['markdown_path']).write_text('changed after approval')
            with self.assertRaisesRegex(ValueError,'source (bytes changed|hash missing or mismatched)'):
                d.assemble(run/'prepared.json',None,run/'selected.json')


class StartupAndNetworkTests(unittest.TestCase):
    def test_404_once_temporary_failures_bounded(self):
        def response(code):
            r=requests.Response();r.status_code=code;r.url='https://arxiv.org/html/2609.12345v1';r._content=b'ok';return r
        with patch('requests.get',return_value=response(404)) as get, patch.object(sources.time,'sleep'):
            with self.assertRaises(RuntimeError):d.request_bytes('https://arxiv.org/html/2609.12345v1',attempts=3)
            self.assertEqual(1,get.call_count)
        with patch('requests.get',side_effect=[response(503),response(200)]) as get,patch.object(sources.time,'sleep'):
            self.assertEqual(b'ok',d.request_bytes('https://arxiv.org/rss',attempts=3)[0]);self.assertEqual(2,get.call_count)
        with patch('requests.get',return_value=response(503)) as get,patch.object(sources.time,'sleep'):
            with self.assertRaises(RuntimeError):d.request_bytes('https://arxiv.org/rss',attempts=3)
            self.assertEqual(3,get.call_count)

    def test_prepare_is_offline_and_resume_precedes_a_new_run(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);d.atomic_write_json(root/'runtime/state.json',d.new_state())
            with patch.object(d,'check_environment',side_effect=AssertionError('not needed')), patch.object(sources,'request_bytes',side_effect=AssertionError('offline')):
                d.prepare(root,now=datetime(2026,9,30,5,tzinfo=UTC))
            self.assertEqual(['20260930'],d.unfinished_runs(root,d.new_state()))
            with self.assertRaisesRegex(ValueError,'Resume unfinished'):
                d.prepare(root,now=datetime(2026,10,1,5,tzinfo=UTC))


if __name__ == '__main__':unittest.main()

