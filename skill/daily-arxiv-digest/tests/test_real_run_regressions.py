"""Regressions for failures observed in the 2026-09-29 real preview."""
import hashlib
from pathlib import Path
import tempfile
import unittest
import pymupdf
from test_reliability import d


class RealPreviewRegressions(unittest.TestCase):
    def test_line_wrapped_title_words_match_without_accepting_unrelated_pdf(self):
        cases = [
            ("SPRINT: Single-Step Generative Recommendation via Average Probability Velocity",
             "Preprint.\nSPRINT: SINGLE-STEP GENERATIVE RECOMMEN-\nDATION VIA AVERAGE PROBABILITY VELOCITY\nAuthors\n"),
            ("FARE: Deep Reinforcement Learning For Fair Exposure Constrained Uncertainty Aware Financial Content Personalization",
             "Workshop\nFARE: DEEP REINFORCEMENT LEARNING FOR FAIR\nEXPOSURE CONSTRAINED UNCERTAINTY-AWARE FI-\nNANCIAL CONTENT PERSONALIZATION\nAuthors\n"),
        ]
        for title, header in cases:
            with self.subTest(title=title):
                first_page = header + "Unrelated abstract and references. " * 100
                self.assertEqual(1.0, d.title_similarity(title, first_page))
                self.assertLess(d.title_similarity(title, "A Completely Unrelated Image Segmentation Model\n" * 30), 0.5)

    def test_verified_html_can_record_actual_pdf_visual_review(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); pdf = root / "current.pdf"
            with pymupdf.open() as document:
                for number in (1, 2):
                    page = document.new_page()
                    page.insert_text((72, 72), f"Synthetic visual review page {number}")
                    page.get_pixmap().save(root / f"page-{number}.png")
                document.save(pdf)
            manifest = root / "manifest.json"
            checks = {"version_match": True, "title_similarity": 1.0, "abstract_coverage": 1.0}
            body = root / "paper.md"; body.write_text("Synthetic extracted text")
            first = root / "first-page.txt"; first.write_text("Synthetic first page")
            source = {"pdf_path": str(pdf), "markdown_path": str(body),
                      "industry_signals": {"first_page_path": str(first)}}
            d.atomic_write_json(manifest, {**source, "source_hashes": d.source_hashes(source),
                "method": "arxiv_html", "status": "verified", "checks": checks,
                "selected_figures": [{"page": 2}]})
            d.render_pages(manifest, "1,2")
            d.approve_visual_review(manifest, "1,2", "Actually inspected the title, figure and evidence pages.")
            result = d.load_json(manifest, {})
            self.assertEqual("visual_review_passed", result["status"])
            self.assertEqual("arxiv_html", result["method"])
            self.assertEqual(checks, result["checks"])
            self.assertEqual(hashlib.sha256(pdf.read_bytes()).hexdigest(), result["visual_review"]["pdf_sha256"])
            with self.assertRaisesRegex(ValueError, "actual evidence pages"):
                d.approve_visual_review(manifest, "1,2,3", "Page 3 is not part of this current PDF.")
            result["status"] = "needs_manual_review"
            d.atomic_write_json(manifest, result)
            with self.assertRaisesRegex(ValueError, "cannot be approved"):
                d.approve_visual_review(manifest, "1,2", "Identity problems must not be bypassed by visual approval.")


if __name__ == "__main__":
    unittest.main()
