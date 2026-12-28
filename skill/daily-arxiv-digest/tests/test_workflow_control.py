"""Control-flow regressions independent of PDF and rendering dependencies."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import arxiv_digest as cli
import review
import sources
from common import atomic_write_json, load_json
from state_store import new_state


class WorkflowControlTests(unittest.TestCase):
    def test_wrong_xml_response_cannot_be_successful_empty_source(self):
        with self.assertRaisesRegex(ValueError, "Atom feed"):
            sources.parse_atom(b"<html><body>Proxy error</body></html>")
        self.assertEqual([], sources.parse_atom(b'<feed xmlns="http://www.w3.org/2005/Atom"/>'))

    def test_conflicting_pdf_stamps_require_manual_review(self):
        page = SimpleNamespace(rect=SimpleNamespace(width=600, height=800),
            get_text=lambda _: [(0, 0, 600, 20, "arXiv:2610.00001v1"),
                                (0, 25, 600, 45, "arXiv:2610.00001v2")])
        with self.assertRaises(review.IdentityReviewRequired):
            review.pdf_version_id(page)

    def test_audit_returns_every_abstract_exclusion(self):
        papers = [{"versioned_id": f"2610.{i:05}v1", "title": f"Paper {i}"} for i in range(8)]
        decisions = {p["versioned_id"]: {"status": "excluded", "stage": "abstract",
                     "gate": "off_topic", "reason": "Methods do not address retrieval or ranking."} for p in papers}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            atomic_write_json(root / "prepared.json", {"candidates": papers})
            atomic_write_json(root / "selected.json", {"paper_ids": [], "decisions": decisions})
            audited = review.screening_audit(root / "prepared.json", root / "selected.json")
            self.assertEqual(set(decisions), {row["paper"]["versioned_id"] for row in audited})

    def test_identity_failure_is_held_and_network_failure_is_retryable(self):
        paper = {"versioned_id": "2610.00001v1", "title": "Example"}
        for error, retry in ((review.IdentityReviewRequired("version mismatch"), "manual"),
                             (RuntimeError("HTTP 503"), "automatic")):
            with self.subTest(retry=retry), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                atomic_write_json(root / "prepared.json", {"candidates": [paper]})
                atomic_write_json(root / "shortlist.json", {"paper_ids": [paper["versioned_id"]]})
                with patch.object(review, "pdf_source", side_effect=error):
                    review.screen_candidates(root / "prepared.json", root / "shortlist.json")
                result = load_json(root / "papers" / paper["versioned_id"] / "screening.json", {})
                self.assertEqual(retry, result["retry"])
                self.assertEqual("unavailable", result["status"])

    def test_manual_pending_waits_until_a_new_enqueue(self):
        paper = {"versioned_id": "2610.00001v1", "title": "Example", "abstract": "A retrieval model",
                 "authors": ["Author"], "categories": ["cs.IR"], "abs_url": "https://arxiv.org/abs/2610.00001v1",
                 "pdf_url": "https://arxiv.org/pdf/2610.00001v1", "html_url": "https://arxiv.org/html/2610.00001v1"}
        for wake in (False, True):
            with self.subTest(wake=wake), tempfile.TemporaryDirectory() as td:
                root = Path(td); state = new_state()
                state["pending_versions"][paper["versioned_id"]] = {
                    "paper": paper, "retry": "manual", "decision": {"status": "pending", "retry": "manual"},
                    "intake_requested_at": "2026-10-08T05:00:00+00:00"}
                atomic_write_json(root / "runtime/state.json", state)
                atomic_write_json(root / "paper.json", paper)
                sources.enqueue(root, root / "paper.json", "Explicit identity review",
                                now=datetime(2026, 10, 9 if wake else 8, 5, tzinfo=timezone.utc))
                prepared = sources.prepare(root, now=datetime(2026, 10, 10, 5, tzinfo=timezone.utc))
                result = load_json(prepared, {})
                self.assertEqual([paper] if wake else [], result["candidates"])
                self.assertEqual([] if wake else [paper["versioned_id"]], result["deferred_pending"])

    def test_modern_pending_requires_explicit_retry_policy(self):
        key = "2610.00001v1"
        prepared = {"skill": {"version": "3.3.0"}, "candidates": [{"versioned_id": key}]}
        with tempfile.TemporaryDirectory() as td:
            selected = Path(td) / "selected.json"
            atomic_write_json(selected, {"paper_ids": [], "decisions": {
                key: {"status": "pending", "stage": "fulltext", "reason": "Source unavailable"}}})
            with self.assertRaisesRegex(ValueError, "retry"):
                review.read_screening(prepared, selected)

    def test_empty_preview_cli_does_not_require_a_fake_digest_path(self):
        args = cli.build_parser().parse_args(["finish", "--prepared", "prepared.json",
                                             "--selected", "selected.json", "--preview"])
        self.assertIsNone(args.digest)
        self.assertTrue(args.preview)


if __name__ == "__main__":
    unittest.main()
