import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from PIL import Image

SCRIPT = Path(__file__).parents[1] / "scripts" / "arxiv_digest.py"
SPEC = importlib.util.spec_from_file_location("digest_reliability", SCRIPT)
d = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = d
SPEC.loader.exec_module(d)
UTC = timezone.utc
PAPER = {"arxiv_id": "2609.00001", "versioned_id": "2609.00001v1", "title": "Pending paper"}


class ScreeningTests(unittest.TestCase):
    def setup_run(self, root, status="pending"):
        run = root / "runtime/runs/20260918"
        run.mkdir(parents=True)
        prepared = {"candidates": [PAPER], "window": {"start": "2026-09-17T00:00:00+00:00", "end": "2026-09-18T05:00:00+00:00"}}
        state = d.new_state()
        d.atomic_write_json(d.Paths(root, "20260918").state, state)
        skill = d.release_identity(SCRIPT.parent.parent)
        prepared.update(schema_version=3, state_sha256=d.json_hash(state), coverage={"status": "covered"},
                        skill={"version": skill["version"], "fingerprint": skill["fingerprint"]})
        d.atomic_write_json(run / "state-before.json", state)
        decision = {"status": status, "stage": "abstract", "reason": "Full text unavailable" if status == "pending" else "Task is off-topic", "gate": "off_topic"}
        if status == "pending":
            decision["retry"] = "automatic"
        selected = {"paper_ids": [], "decisions": {PAPER["versioned_id"]: decision}}
        d.atomic_write_json(run / "prepared.json", prepared)
        d.atomic_write_json(run / "selected.json", selected)
        return run, prepared

    def complete(self, root, run, prepared):
        state_path = d.Paths(root, "20260918").state
        state, record = d.complete_run(
            d.read_state(state_path), prepared, d.read_screening(prepared, run / "selected.json"),
            run_id=run.name, digest_path=None, manifest_hash="synthetic-manifest",
            completed_at="2026-09-18T05:10:00+00:00")
        d.atomic_write_json(state_path, state)
        return state, record

    def test_missing_decision_blocks_completion_without_changing_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, prepared = self.setup_run(root)
            state_path = d.Paths(root, "20260918").state
            before = state_path.read_bytes()
            d.atomic_write_json(run / "selected.json", {"paper_ids": []})
            with self.assertRaisesRegex(ValueError, "every candidate"):
                self.complete(root, run, prepared)
            self.assertEqual(before, state_path.read_bytes())

    def test_pending_is_not_screened_and_survives_outside_next_window(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, prepared = self.setup_run(root)
            state, record = self.complete(root, run, prepared)
            self.assertNotIn(PAPER["versioned_id"], state["screened_versions"])
            self.assertEqual("partial", record["status"])
            self.assertEqual("not_needed", record["delivery_status"])
            next_run = d.prepare(root, now=datetime(2026, 9, 25, 5, tzinfo=UTC))
            self.assertEqual([PAPER], d.load_json(next_run, {})["candidates"])

    def test_excluded_is_screened(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, prepared = self.setup_run(root, "excluded")
            state, record = self.complete(root, run, prepared)
            self.assertIn(PAPER["versioned_id"], state["screened_versions"])
            self.assertEqual("success", record["status"])
            self.assertIsNone(record["digest_path"])

    def test_preview_never_changes_existing_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _ = self.setup_run(root)
            state_path = d.Paths(root, "20260918").state
            d.atomic_write_json(state_path, {**d.new_state(), "sentinel": "keep"})
            before = state_path.read_bytes()
            result = d.finish(root, run / "prepared.json", None, run / "selected.json", preview=True)
            self.assertEqual(before, state_path.read_bytes())
            self.assertEqual("validated_preview", d.load_json(result, {})["status"])

    def test_existing_prepared_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _ = self.setup_run(root)
            before = (run / "prepared.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "run already exists"):
                d.prepare(root, now=datetime(2026, 9, 18, 5, tzinfo=UTC))
            self.assertEqual(before, (run / "prepared.json").read_bytes())

    def test_selected_decision_requires_selected_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, prepared = self.setup_run(root, "selected")
            with self.assertRaises(ValueError):
                d.read_screening(prepared, run / "selected.json")


class RssCoverageTests(unittest.TestCase):
    def coverage(self, start, end, batch, previous="", skipped=None):
        return d.announcement_coverage(
            [{"announcement_at": batch.isoformat(), "skipped_days": sorted(skipped or set()), "papers": [{"versioned_id": "2609.00001v1"}]}],
            {"last_rss_batch": previous}, start, end)

    def test_stale_feed_does_not_certify_empty_window(self):
        result = self.coverage(datetime(2026,9,17,6,tzinfo=UTC), datetime(2026,9,18,5,tzinfo=UTC), datetime(2026,9,17,5,tzinfo=UTC))
        self.assertEqual("limited", result["status"])
        self.assertIn("2026-09-18", result["missing_announcement_dates"])

    def test_30_hour_jitter_uses_contiguous_batch(self):
        result = self.coverage(datetime(2026,9,16,23,tzinfo=UTC), datetime(2026,9,18,5,6,tzinfo=UTC), datetime(2026,9,18,5,tzinfo=UTC), "2026-09-17T05:00:00+00:00")
        self.assertEqual("covered", result["status"])

    def test_missing_weekday_batch_is_explicit(self):
        result = self.coverage(datetime(2026,9,15,23,tzinfo=UTC), datetime(2026,9,18,5,6,tzinfo=UTC), datetime(2026,9,18,5,tzinfo=UTC), "2026-09-16T05:00:00+00:00")
        self.assertEqual(["2026-09-17"], result["missing_announcement_dates"])

    def test_declared_weekend_can_bridge_known_batches(self):
        result = self.coverage(datetime(2026,9,18,0,tzinfo=UTC), datetime(2026,9,21,5,6,tzinfo=UTC), datetime(2026,9,21,5,tzinfo=UTC), "2026-09-18T05:00:00+00:00", {"saturday", "sunday"})
        self.assertEqual("covered", result["status"])

    def test_bootstrap_does_not_claim_historical_announcement_coverage(self):
        result = self.coverage(datetime(2026,9,15,5,tzinfo=UTC), datetime(2026,9,18,5,6,tzinfo=UTC), datetime(2026,9,18,5,tzinfo=UTC))
        self.assertEqual("limited", result["status"])

    def empty_batch(self, when):
        return {"announcement_at": when.isoformat(), "skipped_days": ["saturday", "sunday"], "papers": []}

    def test_dated_feed_without_items_does_not_certify_its_announcement(self):
        # 2026-10-29: the RSS channel carried the new pubDate but no <item> yet.
        result = d.announcement_coverage([self.empty_batch(datetime(2026,10,29,4,tzinfo=UTC))],
            {"last_rss_batch": "2026-10-28T04:00:00+00:00"},
            datetime(2026,10,28,23,tzinfo=UTC), datetime(2026,10,29,5,1,tzinfo=UTC))
        self.assertEqual("limited", result["status"])
        self.assertEqual(["2026-10-29"], result["missing_announcement_dates"])
        self.assertEqual(["2026-10-29"], result["empty_announcement_dates"])
        self.assertIn("no items", result["note"])
        self.assertNotIn("rss_batch", result)  # last_rss_batch must not advance past it

    def test_populated_snapshot_of_same_announcement_certifies_after_empty_one(self):
        populated = {**self.empty_batch(datetime(2026,11,3,5,tzinfo=UTC)), "papers": [PAPER]}
        result = d.announcement_coverage([self.empty_batch(datetime(2026,11,3,5,tzinfo=UTC)), populated],
            {"last_rss_batch": "2026-11-02T05:00:00+00:00"},
            datetime(2026,11,2,23,tzinfo=UTC), datetime(2026,11,3,11,tzinfo=UTC))
        self.assertEqual("covered", result["status"])
        self.assertEqual("2026-11-03T05:00:00+00:00", result["rss_batch"])
        self.assertNotIn("empty_announcement_dates", result)

    def test_empty_day_stays_missing_when_later_batches_arrive(self):
        populated = {**self.empty_batch(datetime(2026,11,2,5,tzinfo=UTC)), "papers": [PAPER]}
        result = d.announcement_coverage([self.empty_batch(datetime(2026,10,30,4,tzinfo=UTC)), populated],
            {"last_rss_batch": "2026-10-29T04:00:00+00:00"},
            datetime(2026,10,29,23,tzinfo=UTC), datetime(2026,11,2,6,tzinfo=UTC))
        self.assertEqual("limited", result["status"])
        self.assertEqual(["2026-10-30"], result["missing_announcement_dates"])
        self.assertEqual("2026-11-02T05:00:00+00:00", result["rss_batch"])

    def test_empty_feed_run_records_gap_and_keeps_rss_progress(self):
        from test_sources import RSS_ITEM
        import sources
        item = RSS_ITEM[RSS_ITEM.index(b"    <item>"):RSS_ITEM.index(b"    </item>") + 12]
        feed = RSS_ITEM.replace(item, b"").replace(b"<channel>", b"<channel><pubDate>Mon, 14 Sep 2026 05:00:00 +0000</pubDate>")
        now = datetime(2026, 9, 14, 5, 10, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as td, \
                patch.object(sources, "release_identity", return_value={"version": "fixture", "fingerprint": "fixture"}):
            root = Path(td); state = d.new_state()
            state["last_rss_batch"] = "2026-09-11T05:00:00+00:00"
            state["last_discovery_at"] = "2026-09-11T05:10:00+00:00"
            d.atomic_write_json(root / "runtime/state.json", state)
            with patch.object(sources, "request_bytes", return_value=(feed, d.RSS_URL, "rss")):
                sources.capture(root, now=now)
            prepared = d.load_json(sources.prepare(root, now=now), {})
            self.assertEqual([], prepared["candidates"])
            self.assertEqual("limited", prepared["coverage"]["status"])
            self.assertEqual(["2026-09-14"], prepared["coverage"]["empty_announcement_dates"])
            after, run = d.complete_run(state, prepared, {}, run_id="20260914", digest_path=None,
                                        manifest_hash="empty-feed", completed_at=now.isoformat())
            self.assertEqual("limited", run["coverage_status"])
            self.assertEqual("partial", run["status"])
            self.assertEqual(1, len(after["coverage_gaps"]))
            self.assertIn("no items", after["coverage_gaps"][0]["reason"])
            self.assertEqual("2026-09-11T05:00:00+00:00", after["last_rss_batch"])


class AutomaticRetryBudgetTests(unittest.TestCase):
    PENDING = {"status": "pending", "stage": "fulltext", "retry": "automatic",
               "reason": "两个官方精确版本 PDF 地址均返回 404"}

    def run_once(self, state, intake=None):
        prepared = {"candidates": [PAPER], "state_sha256": d.json_hash(state), "intake": intake or {},
                    "window": {"start": "2026-11-03T00:00:00+00:00", "end": "2026-11-04T05:00:00+00:00"},
                    "coverage": {"status": "covered"}}
        return d.complete_run(state, prepared, {PAPER["versioned_id"]: dict(self.PENDING)}, run_id="20261104",
                              digest_path=None, manifest_hash="x", completed_at="2026-11-04T05:00:00+00:00")

    def test_repeated_automatic_failure_is_held_for_enqueue(self):
        state = d.new_state()
        for expected in ("automatic", "automatic", "automatic", "manual"):
            state, run = self.run_once(state)
            state["completed_runs"].clear()
            item = state["pending_versions"][PAPER["versioned_id"]]
            self.assertEqual(expected, item["retry"])
        self.assertEqual(4, item["automatic_attempts"])
        self.assertIn("enqueue", item["decision"]["retry_escalated"])
        self.assertEqual({"automatic": 0, "manual": 1}, run["pending_retries"])

    def test_legacy_attempt_count_and_explicit_wake(self):
        state = d.new_state()
        state["pending_versions"][PAPER["versioned_id"]] = {
            "paper": PAPER, "decision": dict(self.PENDING), "retry": "automatic", "attempts": 3}
        held, _ = self.run_once(state)
        self.assertEqual("manual", held["pending_versions"][PAPER["versioned_id"]]["retry"])
        held["completed_runs"].clear()
        woken, _ = self.run_once(held, intake={PAPER["versioned_id"]: {"reason": "retry", "requested_at": "2026-11-04T00:00:00+00:00"}})
        item = woken["pending_versions"][PAPER["versioned_id"]]
        self.assertEqual(("automatic", 1, 5), (item["retry"], item["automatic_attempts"], item["attempts"]))


class AssetTests(unittest.TestCase):
    def test_fake_png_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td)/"a.png"; img.write_bytes(b"png")
            errors = d.validate_figures("## 关键方法\n\n![图](assets/a.png)", {"selected_figures": [{"path": str(img)}]}, Path(td))
            self.assertTrue(any("cannot be decoded" in e for e in errors))

    def test_truncated_png_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td)/"a.png"; Image.new("RGB", (30,30)).save(img)
            img.write_bytes(img.read_bytes()[:40])
            self.assertTrue(d.validate_figures("## 关键方法\n\n![图](a.png)", {"selected_figures": [{"path": str(img)}]}, Path(td)))

    def test_same_basename_wrong_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); img=root/"assets/a.png"; img.parent.mkdir(); Image.new("RGB",(8,8)).save(img)
            manifest={"selected_figures":[{"path":str(img)}]}
            self.assertTrue(d.validate_figures("![图](wrong/a.png)",manifest,root))
            self.assertEqual([],d.validate_figures("![图](assets/a.png)",manifest,root))

if __name__ == "__main__":
    unittest.main()

