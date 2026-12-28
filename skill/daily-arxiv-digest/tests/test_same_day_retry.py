"""Offline same-day retry contracts: retain the first attempt and publication safety."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_reliability import d
from test_sources import RSS_ITEM
from test_publication import p
from retention import retention_deletions
import sources

EARLY = datetime(2026, 9, 14, 1, tzinfo=timezone.utc)
LATER = datetime(2026, 9, 14, 6, tzinfo=timezone.utc)
DAY = "20260914"


class SameDayRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.identity = patch.object(sources, "release_identity", return_value={"version": "fixture", "fingerprint": "fixture"})
        self.identity.start(); self.addCleanup(self.identity.stop)
        self.state = d.new_state()
        self.save_state()
        self.original = sources.prepare(self.root, now=EARLY)
        self.original_bytes = self.original.read_bytes()
        self.prepared = d.load_json(self.original, {})
        self.state, self.record = d.complete_run(self.state, self.prepared, {}, run_id=DAY,
            digest_path=None, manifest_hash="original", completed_at=EARLY.isoformat())
        self.save_state()

    def save_state(self):
        d.atomic_write_json(self.root / "runtime/state.json", self.state)

    def capture(self):
        with patch.object(sources, "request_bytes", return_value=(RSS_ITEM, d.RSS_URL, "rss")):
            return sources.capture(self.root, now=LATER)

    def retry(self):
        self.save_state()
        with patch.object(sources, "request_bytes", side_effect=AssertionError("offline prepare")):
            return sources.prepare(self.root, retry_empty=True, now=LATER)

    def test_new_official_batch_creates_attempt_without_rewriting_original_or_gaps(self):
        self.capture()
        before_state = deepcopy(self.state)
        path = self.retry()
        payload = d.load_json(path, {})
        self.assertEqual(DAY + "-r01", path.parent.name)
        self.assertEqual(DAY, payload["retry_of"])
        self.assertEqual(["2609.12345v1"], [x["versioned_id"] for x in payload["candidates"]])
        self.assertEqual(self.original_bytes, self.original.read_bytes())
        self.assertEqual(before_state, d.load_json(self.root / "runtime/state.json", {}))
        self.assertEqual(before_state["coverage_gaps"], payload["open_coverage_gaps"])
        with self.assertRaises(ValueError):
            self.retry()  # An unfinished retry must be resumed, not replaced.

    def test_unchanged_inputs_and_no_fresh_rss_are_rejected(self):
        with self.assertRaises(ValueError):
            self.retry()
        self.assertFalse((self.root / "runtime/runs" / (DAY + "-r01")).exists())

    def test_old_batch_plus_new_inbox_does_not_qualify(self):
        batch = self.capture()
        paper = d.load_json(batch, {})["papers"][0]
        self.state["last_rss_batch"] = d.load_json(batch, {})["announcement_at"]
        self.prepared["source_paths"] = [batch.relative_to(self.root).as_posix(), batch.with_name("rss.xml").relative_to(self.root).as_posix()]
        self.prepared["coverage"]["rss_batch"] = self.state["last_rss_batch"]
        d.atomic_write_json(self.original, self.prepared)
        self.state["completed_runs"][DAY]["coverage"]["rss_batch"] = self.state["last_rss_batch"]
        # Leave the old RSS paper unprocessed: rejection must be freshness, not dedup.
        source = self.root / "paper.json"; d.atomic_write_json(source, paper)
        sources.enqueue(self.root, source, "New explicit request", now=LATER)
        with self.assertRaises(ValueError):
            self.retry()

    def test_fresh_batch_without_unprocessed_candidates_is_rejected(self):
        self.capture()
        self.state["screened_versions"]["2609.12345v1"] = {"decision": {"status": "excluded"}}
        with self.assertRaises(ValueError):
            self.retry()

    def test_requires_completed_unpublished_parent(self):
        self.capture()
        base = deepcopy(self.state)
        variants = ["unfinished", "partial_published", "success_published"]
        for variant in variants:
            with self.subTest(variant=variant):
                self.state = deepcopy(base)
                record = self.state["completed_runs"][DAY]
                if variant == "unfinished":
                    self.state["completed_runs"].clear()
                elif variant == "covered":
                    record["coverage_status"] = "covered"
                elif variant in {"excluded", "pending"}:
                    record["counts"][variant] = 1
                else:
                    record.update(status=variant.split("_")[0], delivery_status="published",
                                  digest_path="digests/2026-09-14/README.md")
                with self.assertRaises(ValueError):
                    self.retry()

    def test_any_unfinished_run_blocks_retry(self):
        self.capture()
        d.atomic_write_json(self.root / "runtime/runs/20260913/prepared.json", {"candidates": []})
        with self.assertRaises(ValueError):
            self.retry()

    def test_empty_then_populated_same_pubdate_keeps_both_and_allows_pending_parent(self):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(RSS_ITEM); channel = root.find("channel")
        item = channel.find("item")
        if channel.find("pubDate") is None:
            ET.SubElement(channel, "pubDate").text = item.findtext("pubDate")
        channel.remove(item)
        with patch.object(sources, "request_bytes", return_value=(ET.tostring(root), d.RSS_URL, "rss")):
            empty = sources.capture(self.root, now=EARLY)
        old = empty.read_bytes(), empty.with_name("rss.xml").read_bytes()
        self.prepared["source_paths"] = [empty.relative_to(self.root).as_posix()]
        d.atomic_write_json(self.original, self.prepared)
        record = self.state["completed_runs"][DAY]
        record.update(coverage_status="covered", counts={"selected": 0, "excluded": 0, "pending": 1})
        record["coverage"]["rss_batch"] = d.load_json(empty, {})["announcement_at"]
        revised = self.capture()
        self.assertNotEqual(empty, revised)
        self.assertEqual(revised, self.capture())
        self.assertEqual(old, (empty.read_bytes(), empty.with_name("rss.xml").read_bytes()))
        payload = d.load_json(self.retry(), {})
        self.assertEqual(["2609.12345v1"], [p["versioned_id"] for p in payload["candidates"]])

    def test_pending_does_not_admit_another_retry(self):
        self.capture()
        self.prepared["candidates"] = [{"versioned_id":"2609.12345v1"}]
        d.atomic_write_json(self.original, self.prepared)
        with self.assertRaises(ValueError):
            self.retry()

    def test_existing_digest_file_blocks_retry(self):
        self.capture()
        d.atomic_write_text(self.root / "digests/2026-09-14/README.md", "Already published")
        with self.assertRaises(ValueError):
            self.retry()

    def test_attempt_number_is_numeric_at_99(self):
        self.capture()
        for suffix in ("r09", "r99"):
            run_id = DAY + "-" + suffix
            self.state["completed_runs"][run_id] = {**deepcopy(self.record), "run_id": run_id}
            d.atomic_write_json(self.root / "runtime/runs" / run_id / "prepared.json", self.prepared)
        path = self.retry()
        self.assertEqual(DAY + "-r100", path.parent.name)
        self.assertEqual(DAY + "-r99", d.load_json(path, {})["retry_of"])

    def test_original_completion_remains_idempotent_and_manifest_conflict_fails(self):
        unchanged, record = d.complete_run(self.state, self.prepared, {}, run_id=DAY,
            digest_path=None, manifest_hash="original", completed_at=LATER.isoformat())
        self.assertEqual(self.state, unchanged)
        self.assertEqual(self.record, record)
        with self.assertRaises(ValueError):
            d.complete_run(self.state, self.prepared, {}, run_id=DAY, digest_path=None,
                           manifest_hash="different", completed_at=LATER.isoformat())

    def test_retry_rejects_stale_state_at_completion(self):
        self.capture()
        payload = d.load_json(self.retry(), {})
        changed = deepcopy(self.state); changed["updated_at"] = LATER.isoformat()
        decisions = {x["versioned_id"]: {"status": "excluded"} for x in payload["candidates"]}
        with self.assertRaisesRegex(ValueError, "state changed"):
            d.complete_run(changed, payload, decisions, run_id=DAY + "-r01", digest_path=None,
                           manifest_hash="retry", completed_at=LATER.isoformat())


class RetryPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.run = self.root / "runtime/runs/20260914-r01"
        self.state = d.new_state()
        self.state["completed_runs"][DAY] = {"coverage_status": "limited",
            "counts": {"selected": 0, "excluded": 0, "pending": 0}, "digest_path": None}
        self.prepared = self.run / "prepared.json"
        d.atomic_write_json(self.prepared, {"state_sha256": p.json_hash(self.state), "source_paths": [], "retry_of": DAY})
        d.atomic_write_json(self.run / "state-before.json", self.state)
        d.atomic_write_json(self.run / "selected.json", {"paper_ids": ["2609.12345v1"]})

    def tree(self, names):
        records = [{**p.describe(self.root, self.root / name), "type": "blob"} for name in names]
        data = p.json_bytes(self.state)
        records.append({**p.describe_bytes("runtime/state.json", data), "type": "blob"})
        return {"commit_sha": "a" * 40, "sha": "b" * 40, "tree": records}, data

    def test_suffix_paths_and_index_use_plain_calendar_date(self):
        run, selected, report = p.run_paths(self.root, self.prepared)
        self.assertEqual(self.run.resolve(), run.resolve())
        self.assertEqual((self.root / "digests/2026-09-14/README.md").resolve(), report.resolve())
        d.atomic_write_text(report, "# 搜广推论文速递｜2026-09-14｜Fixture\n")
        result = p.update_index(self.root, self.prepared, selected, "# Archive\n\n## 论文解读\n").read_text()
        self.assertIn("digests/2026-09-14/README.md", result)
        self.assertNotIn("-r01", result)

    def test_checkpoint_cannot_replace_prepared_bytes(self):
        name = self.prepared.relative_to(self.root).as_posix()
        tree, state = self.tree([name])
        payload = d.load_json(self.prepared, {}); payload["unexpected_change"] = True
        d.atomic_write_json(self.prepared, payload)
        with self.assertRaisesRegex(ValueError, "immutable"):
            p.make_plan(self.root, "checkpoint", "a" * 40, tree,
                        remote_state=state, prepared=self.prepared)

    def test_direct_publish_cannot_replace_checkpointed_prepared_bytes(self):
        name = self.prepared.relative_to(self.root).as_posix()
        tree, state = self.tree([name])
        payload = d.load_json(self.prepared, {}); payload["unexpected_change"] = True
        d.atomic_write_json(self.prepared, payload)
        with self.assertRaisesRegex(ValueError, "immutable"):
            p.make_plan(self.root, "complete", "a" * 40, tree,
                        remote_state=state, prepared=self.prepared)

    def test_publication_rejects_remote_digest_before_rendering(self):
        report = self.root / "digests/2026-09-14/README.md"
        d.atomic_write_text(report, "Existing remote edition")
        tree, state = self.tree([report.relative_to(self.root).as_posix()])
        with patch.object(p, "publication_manifest", side_effect=AssertionError("must reject before manifest")):
            with self.assertRaisesRegex(ValueError, "same-day digest already exists"):
                p.make_plan(self.root, "complete", "a" * 40, tree,
                            remote_state=state, prepared=self.prepared)

    def test_publication_rejects_state_only_partial_or_success_digest(self):
        for status in ("partial", "success"):
            with self.subTest(status=status):
                self.state["completed_runs"][DAY + "-r00"] = {
                    "status": status, "digest_path": "digests/2026-09-14/README.md"}
                payload = d.load_json(self.prepared, {})
                payload["state_sha256"] = p.json_hash(self.state)
                d.atomic_write_json(self.prepared, payload)
                tree, state = self.tree([])
                with self.assertRaisesRegex(ValueError, "same-day digest already exists"):
                    p.make_plan(self.root, "complete", "a" * 40, tree,
                                remote_state=state, prepared=self.prepared)

    def test_unchanged_prepared_checkpoint_is_allowed(self):
        name = self.prepared.relative_to(self.root).as_posix()
        tree, state = self.tree([name])
        plan = p.make_plan(self.root, "checkpoint", "a" * 40, tree,
                           remote_state=state, prepared=self.prepared)
        self.assertIn(name, {item["path"] for item in plan["files"]})

    def test_retention_keeps_all_latest_day_attempts_then_rolls_day(self):
        ids = ["20260913", "20260914", "20260914-r01", "20260914-r99", "20260914-r100"]
        remote = {}
        for run_id in ids:
            self.state["completed_runs"][run_id] = {}
            path = self.root / "runtime/runs" / run_id / "old.txt"
            d.atomic_write_text(path, run_id)
            remote[path.relative_to(self.root).as_posix()] = p.describe(self.root, path)
        deleted = retention_deletions(self.root, self.state, remote)
        self.assertEqual({"runtime/runs/20260913/old.txt"}, {x["path"] for x in deleted})
        self.state["completed_runs"]["20260915"] = {}
        deleted = retention_deletions(self.root, self.state, remote)
        self.assertEqual(set(remote), {x["path"] for x in deleted})


class RetryEndToEndTests(unittest.TestCase):
    def test_retry_publishes_once_and_preserves_empty_parent_in_bare_git(self):
        import json
        import test_publication
        from test_durable_runs import fixture_run

        # Reuse setup only, not inheritance: do not rerun the old transport suite.
        test_publication.PublicationTests.setUp(self)
        git = test_publication.git
        old_run, report, _, _ = fixture_run(self.root)
        run = old_run.with_name(old_run.name + "-r01")
        path_moves = [(str(old_run), str(run)), (str(old_run.resolve()), str(run.resolve()))]
        old_run.rename(run)
        for name in ("publication-manifest.json", "receipt.json"):
            (run / name).unlink(missing_ok=True)
        # Decode JSON first: Windows paths contain escaped backslashes, and
        # tempfile paths may have both 8.3 and resolved long-name spellings.
        def relocate(value):
            if isinstance(value, dict):
                return {key: relocate(item) for key, item in value.items()}
            if isinstance(value, list):
                return [relocate(item) for item in value]
            if isinstance(value, str):
                for old, new in path_moves:
                    if value == old or value.startswith(old + "/") or value.startswith(old + "\\"):
                        return new + value[len(old):]
            return value

        source_bytes = {path: path.read_bytes() for path in (run / "papers").rglob("*")
                        if path.is_file() and path.suffix != ".json"}
        for path in run.rglob("*.json"):
            d.atomic_write_json(path, relocate(d.load_json(path, {})))
        for path, original in source_bytes.items():
            self.assertEqual(original, path.read_bytes())

        initial = d.new_state()
        parent = d.load_json(run / "prepared.json", {})
        parent.update(candidates=[], coverage={"status": "limited", "note": "Late official batch"},
                      window={"start": "2026-09-28T01:00:00+00:00", "end": "2026-09-29T01:00:00+00:00"})
        parent_state, parent_record = d.complete_run(initial, parent, {}, run_id=old_run.name,
            digest_path=None, manifest_hash="empty-parent", completed_at="2026-09-29T01:05:00+00:00")
        d.atomic_write_json(old_run / "prepared.json", parent)
        d.atomic_write_json(old_run / "run.json", parent_record)
        parent_bytes = (old_run / "prepared.json").read_bytes()
        d.atomic_write_json(self.root / "runtime/state.json", parent_state)
        git(self.root, "add", "runtime/state.json", str((old_run / "prepared.json").relative_to(self.root)),
            str((old_run / "run.json").relative_to(self.root)))
        git(self.root, "commit", "-m", "fixture completed empty parent")
        git(self.root, "push", "origin", "main")

        prepared = d.load_json(run / "prepared.json", {})
        prepared.update(state_sha256=d.json_hash(parent_state), retry_of=old_run.name)
        d.atomic_write_json(run / "prepared.json", prepared)
        d.atomic_write_json(run / "state-before.json", parent_state)
        d.assemble(run / "prepared.json", report, run / "selected.json")
        before = self.repo.fetch()
        result = p.publish(self.repo, run / "prepared.json")
        self.assertTrue(result["new_delivery"])
        self.assertTrue(result["state_saved"])
        final = self.repo.fetch()
        self.assertEqual("1", git(self.root, "rev-list", "--count", f"{before}..{final}"))
        state = json.loads(self.repo.state(final))
        self.assertEqual(parent_record, state["completed_runs"][old_run.name])
        self.assertIn(run.name, state["completed_runs"])
        self.assertIn("2609.00001v1", state["digested_versions"])
        self.assertEqual(parent_state["coverage_gaps"], state["coverage_gaps"])
        tree = p.entries(self.repo.tree(final), final)
        self.assertIn("digests/2026-09-29/README.md", tree)
        self.assertFalse(any(name.startswith("digests/") and "-r01" in name for name in tree))
        self.assertEqual(parent_bytes, self.repo.git("show", f"{final}:runtime/runs/20260929/prepared.json"))
        repeated = p.publish(self.repo, run / "prepared.json")
        self.assertEqual(final, repeated["commit"])
        self.assertTrue(repeated["already_complete"])
        self.assertFalse(repeated["new_delivery"])


if __name__ == "__main__":
    unittest.main()
