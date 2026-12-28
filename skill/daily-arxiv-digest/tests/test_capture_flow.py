"""Stage boundaries: daily capture survives unrelated failures and resumes exactly."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_reliability import d
from test_sources import RSS_ITEM
import sources

UTC = timezone.utc
NOW = datetime(2026, 9, 14, 6, tzinfo=UTC)


class CaptureFlowTests(unittest.TestCase):
    def test_status_warns_about_previous_weekday_and_empty_feed_without_writing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            batch = self.capture(root)
            state = d.new_state()
            state["completed_runs"]["20260910"] = {}
            state["last_rss_batch"] = "2026-09-10T04:00:00+00:00"
            d.atomic_write_json(root / "runtime/runs/20260911/prepared.json", {"candidates": []})
            result = sources.run_status(root, state, now=NOW)
            self.assertEqual(["20260911"], result["unfinished_runs"])
            self.assertEqual("20260911", result["previous_workday_missing"])
            self.assertIn("2026-09-11", result["source_warning"])
            self.assertFalse((root / "runtime/state.json").exists())
            state["completed_runs"]["20260911"] = {}
            state["last_rss_batch"] = "2026-09-11T04:00:00+00:00"
            healthy = sources.run_status(root, state, now=NOW)
            self.assertEqual([], healthy["unfinished_runs"])
            self.assertIsNone(healthy["previous_workday_missing"])
            self.assertIsNone(healthy["source_warning"])
            data = d.load_json(batch, {})
            data["papers"] = []
            d.atomic_write_json(batch, data)
            self.assertIn("no items", sources.run_status(root, state, now=NOW)["source_warning"])
            batch.with_name("rss.xml").unlink()
            self.assertIn("Missing rss.xml", sources.run_status(root, state, now=NOW)["source_warning"])

    def capture(self, root):
        with patch.object(sources, "request_bytes", return_value=(RSS_ITEM, d.RSS_URL, "rss")):
            return d.capture(root, now=NOW)

    def test_backfill_outage_cannot_discard_captured_batch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            batch_path = self.capture(root)
            before = batch_path.read_bytes()
            with patch.object(sources, "request_bytes", side_effect=RuntimeError("HTTP 429")):
                with self.assertRaisesRegex(RuntimeError, "API endpoints failed"):
                    d.backfill(root, datetime(2026,9,10,tzinfo=UTC), NOW)
            self.assertEqual(before, batch_path.read_bytes())
            d.init_state(root, None, True)
            with patch.object(sources, "request_bytes", side_effect=AssertionError("prepare must be offline")):
                prepared = d.load_json(d.prepare(root, now=NOW), {})
            self.assertEqual(["2609.12345v1"], [p["versioned_id"] for p in prepared["candidates"]])
            self.assertEqual("limited", prepared["coverage"]["status"])
            self.assertIn("runtime/batches/2026-09-14/rss.xml", prepared["source_paths"])

    def test_capture_is_allowed_while_an_old_prepared_run_needs_resume(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); d.init_state(root, None, True)
            d.atomic_write_json(root / "runtime/runs/20260913/prepared.json", {"candidates": []})
            self.assertTrue(self.capture(root).is_file())
            self.assertEqual(["20260913"], d.unfinished_runs(root, d.new_state()))
            with self.assertRaisesRegex(ValueError, "Resume unfinished run"):
                d.prepare(root, now=NOW)
            self.assertFalse((root / "runtime/runs/20260914/prepared.json").exists())

    def test_repeated_capture_keeps_original_evidence_when_only_build_time_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); path = self.capture(root)
            before = path.read_bytes()
            changed = RSS_ITEM.replace(b"<lastBuildDate>Mon, 14 Sep", b"<lastBuildDate>Tue, 15 Sep")
            with patch.object(sources, "request_bytes", return_value=(changed, d.RSS_URL, "rss")):
                self.assertEqual(path, d.capture(root))
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(RSS_ITEM, path.with_name("rss.xml").read_bytes())

    def test_next_day_reuses_saved_source_even_when_network_is_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); self.capture(root); d.init_state(root, None, True)
            with patch.object(sources, "request_bytes", side_effect=AssertionError("offline")):
                path = d.prepare(root, now=datetime(2026,9,15,6,tzinfo=UTC))
            self.assertEqual(1, len(d.load_json(path, {})["candidates"]))

    def test_capture_dependency_check_does_not_require_math_or_pdf(self):
        with patch.object(d, "validate_math_syntax", side_effect=AssertionError("unrelated stage")), \
             patch("importlib.util.find_spec", side_effect=lambda name: object() if name == "requests" else None):
            self.assertTrue(d.check_environment("capture")["ok"])

    def test_inbox_rechecks_a_previous_exclusion_and_is_consumed_by_request_identity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); batch_path = self.capture(root)
            paper = d.load_json(batch_path, {})["papers"][0]; key = paper["versioned_id"]
            source = root / "paper.json"; d.atomic_write_json(source, paper)
            state = d.new_state()
            state["screened_versions"][key] = {"screened_at": "2026-09-13T06:00:00+00:00"}
            d.atomic_write_json(root / "runtime/state.json", state)
            intake = d.enqueue(root, source, "Review unsupported abstract exclusion", now=NOW)
            path = d.prepare(root, now=NOW)
            prepared = d.load_json(path, {})
            self.assertEqual([key], [p["versioned_id"] for p in prepared["candidates"]])
            self.assertNotIn(intake.relative_to(root).as_posix(), prepared["source_paths"])
            self.assertEqual(paper, prepared["candidates"][0])
            self.assertEqual({"reason": "Review unsupported abstract exclusion", "requested_at": NOW.isoformat()}, prepared["intake"][key])
            state["screened_versions"][key]["screened_at"] = "2026-09-14T07:00:00+00:00"
            state["screened_versions"][key]["intake_requested_at"] = NOW.isoformat()
            state["completed_runs"]["20260914"] = {"status": "success"}
            d.atomic_write_json(root / "runtime/state.json", state)
            second = d.load_json(d.prepare(root, now=datetime(2026,9,15,6,tzinfo=UTC)), {})
            self.assertEqual([], second["candidates"])

    def test_enqueue_after_prepare_is_not_consumed_by_later_completion(self):
        for old_request in (None, "2026-09-29T04:00:00+00:00"):
            with self.subTest(old_request=old_request), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                run = root / "runtime/runs/20260929"
                paper = {"arxiv_id": "2609.00002", "versioned_id": "2609.00002v1",
                         "title": "Previously excluded paper", "authors": ["Fixture"], "categories": ["cs.IR"],
                         "abstract": "Synthetic metadata for an enqueue timing regression.",
                         "abs_url": "https://arxiv.org/abs/2609.00002v1",
                         "pdf_url": "https://arxiv.org/pdf/2609.00002v1",
                         "html_url": "https://arxiv.org/html/2609.00002v1"}
                key = paper["versioned_id"]
                state = d.new_state()
                prepared = {"candidates": [paper], "state_sha256": d.json_hash(state),
                            "window": {"start": "2026-09-28T05:00:00+00:00",
                                       "end": "2026-09-29T05:00:00+00:00"},
                            "coverage": {"status": "covered"}}
                if old_request:
                    prepared["intake"] = {key: {"requested_at": old_request, "reason": "Original request"}}
                d.atomic_write_json(run / "prepared.json", prepared)
                source = root / "paper.json"; d.atomic_write_json(source, paper)
                requested = datetime(2026,9,29,6,tzinfo=UTC)
                d.enqueue(root, source, "New request after this run was prepared", now=requested)
                decisions = {key: {"status": "excluded", "stage": "abstract", "gate": "off_topic",
                                   "reason": "Original screening decision"}}
                state, _ = d.complete_run(state, prepared, decisions, run_id=run.name,
                                          digest_path=None, manifest_hash="synthetic-manifest",
                                          completed_at="2026-09-29T07:00:00+00:00")
                d.atomic_write_json(root / "runtime/state.json", state)
                recorded = state["screened_versions"][key]
                if old_request:
                    self.assertEqual(old_request, recorded["intake_requested_at"])
                else:
                    self.assertNotIn("intake_requested_at", recorded)
                next_run = d.load_json(d.prepare(root, now=datetime(2026,10,3,6,tzinfo=UTC)), {})
                self.assertIn(key, [item["versioned_id"] for item in next_run["candidates"]])
                self.assertEqual(requested.isoformat(), next_run["intake"][key]["requested_at"])

    def test_selected_resolution_derives_base_id_from_exact_version(self):
        paper = {"versioned_id": "2609.12345v1", "title": "Single identifier"}
        prepared = {"candidates": [paper]}
        self.assertEqual([], d.resolve_selected(prepared, []))
        self.assertEqual([paper], d.resolve_selected(prepared, ["2609.12345"]))
        self.assertEqual([paper], d.resolve_selected(prepared, ["2609.12345v1"]))

    def test_prepared_sources_do_not_accumulate_consumed_history(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); self.capture(root)
            state = d.new_state()
            state["last_rss_batch"] = "2026-09-14T05:00:00+00:00"
            state["last_discovery_at"] = "2026-09-14T06:00:00+00:00"
            state["screened_versions"]["2609.12345v1"] = {"screened_at": "2026-09-14T06:00:00+00:00"}
            d.atomic_write_json(root / "runtime/state.json", state)
            feed = RSS_ITEM.replace(b"Mon, 14 Sep", b"Tue, 15 Sep").replace(b"2609.12345", b"2609.12346")
            with patch.object(sources, "request_bytes", return_value=(feed, d.RSS_URL, "rss")):
                d.capture(root)
            prepared = d.load_json(d.prepare(root, now=datetime(2026,9,15,6,tzinfo=UTC)), {})
            self.assertEqual(["runtime/batches/2026-09-15/batch.json", "runtime/batches/2026-09-15/rss.xml"], prepared["source_paths"])
            self.assertEqual("covered", prepared["coverage"]["status"])
            self.assertEqual(["2609.12346v1"], [p["versioned_id"] for p in prepared["candidates"]])

    def test_api_midway_failure_keeps_raw_pages_but_no_successful_history(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paper = {"versioned_id": "2609.12345v1", "published": "2026-09-14T05:00:00Z",
                     "categories": ["cs.IR"], "primary_category": "cs.IR"}
            responses = [(b"first page", d.API_ENDPOINTS[0], "atom"), RuntimeError("429"), RuntimeError("429")]
            with patch.object(sources, "request_bytes", side_effect=responses), \
                 patch.object(sources, "parse_atom", return_value=[paper]), patch.object(sources.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "API endpoints failed"):
                    d.backfill(root, datetime(2026,9,10,tzinfo=UTC), NOW, page_size=1)
            self.assertEqual(1, len(list((root / "runtime/backfills").glob("*/api-000.xml"))))
            self.assertEqual([], list((root / "runtime/backfills").glob("*/history.json")))


if __name__ == "__main__":
    unittest.main()

