"""Unseen revisions are candidates, not duplicate publications or disposable input."""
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


NOW = datetime(2026, 10, 21, 6, tzinfo=timezone.utc)


class ReplacementRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = d.new_state()
        self.state["last_rss_batch"] = "2026-10-20T04:00:00+00:00"

    def capture(self, entries):
        item = RSS_ITEM[RSS_ITEM.index(b"    <item>"):RSS_ITEM.index(b"    </item>") + 12]
        items = b"".join(item.replace(b"2609.12345v1", f"2610.16979v{v}".encode())
                        .replace(b"2609.12345", b"2610.16979")
                        .replace(b"Type: new", f"Type: {kind}".encode())
                        .replace(b">new<", f">{kind}<".encode()) for v, kind in entries)
        feed = RSS_ITEM.replace(item, items).replace(b"Mon, 14 Sep 2026", b"Wed, 21 Oct 2026")
        with patch.object(sources, "request_bytes", return_value=(feed, d.RSS_URL, "rss")):
            self.batch = d.capture(self.root, now=NOW)
        return d.load_json(self.batch, {})["papers"]

    def prepare(self, now=NOW):
        d.atomic_write_json(self.root / "runtime/state.json", self.state)
        with patch.object(sources, "request_bytes", side_effect=AssertionError("prepare must be offline")):
            return d.load_json(d.prepare(self.root, now=now), {})

    def test_both_replacement_types_and_numeric_latest_version(self):
        self.capture([(3, "replace"), (9, "replace-cross"), (10, "replace"), (2, "replace-cross")])
        prepared = self.prepare()
        self.assertEqual(["2610.16979v10"], [x["versioned_id"] for x in prepared["candidates"]])
        self.assertEqual(4, prepared["counts"]["captured_candidates"])
        self.assertEqual(1, prepared["counts"]["new_candidates"])

    def test_replace_cross_alone_is_recovered(self):
        self.capture([(2, "replace-cross")])
        self.assertEqual("2610.16979v2", self.prepare()["candidates"][0]["versioned_id"])

    def test_cross_candidate_keeps_priority(self):
        self.capture([(3, "replace"), (1, "cross")])
        self.assertEqual(["2610.16979v1"], [x["versioned_id"] for x in self.prepare()["candidates"]])

    def test_new_candidate_keeps_priority(self):
        self.capture([(3, "replace"), (1, "new")])
        self.assertEqual(["2610.16979v1"], [x["versioned_id"] for x in self.prepare()["candidates"]])

    def test_backfill_candidate_keeps_priority(self):
        papers = self.capture([(2, "replace"), (3, "replace-cross")])
        paper = {k: v for k, v in papers[0].items() if k != "announce_type"}
        d.atomic_write_json(self.root / "runtime/backfills/fixture/history.json",
                            {"papers": [paper], "sources": [], "source_paths": []})
        self.assertEqual(["2610.16979v2"], [x["versioned_id"] for x in self.prepare()["candidates"]])

    def test_explicit_inbox_version_keeps_priority(self):
        papers = self.capture([(2, "replace"), (3, "replace-cross")])
        source = self.root / "paper.json"; d.atomic_write_json(source, papers[0])
        d.enqueue(self.root, source, "Explicitly review v2", now=NOW)
        prepared = self.prepare()
        self.assertEqual(["2610.16979v2"], [x["versioned_id"] for x in prepared["candidates"]])
        self.assertIn("2610.16979v2", prepared["intake"])

    def test_known_bases_are_not_reopened_and_automatic_pending_is_preserved(self):
        paper = self.capture([(2, "replace"), (3, "replace-cross")])[0]
        for field, retry, expected in [("screened_versions", None, []), ("digested_versions", None, []),
                                      ("pending_versions", "manual", []),
                                      ("pending_versions", "automatic", ["2610.16979v2"])]:
            with self.subTest(field=field, retry=retry):
                state = d.new_state()
                state[field][paper["versioned_id"]] = {"paper": paper, "retry": retry}
                self.state = state
                prepared = self.prepare()
                self.assertEqual(expected, [x["versioned_id"] for x in prepared["candidates"]])
                (self.root / "runtime/runs/20261021/prepared.json").unlink()

    def test_completed_recovery_does_not_repeat_next_day(self):
        self.capture([(2, "replace"), (3, "replace-cross")])
        prepared = self.prepare()
        decisions = {"2610.16979v3": {"status": "selected", "stage": "fulltext", "reason": "Fixture"}}
        self.state, _ = d.complete_run(self.state, prepared, decisions, run_id="20261021",
                                      digest_path="digests/2026-10-21/README.md", manifest_hash="fixture",
                                      completed_at="2026-10-21T06:30:00+00:00")
        self.assertEqual([], self.prepare(datetime(2026, 10, 22, 6, tzinfo=timezone.utc))["candidates"])

    def test_retention_protects_unseen_and_automatic_pending_revisions(self):
        paper = self.capture([(2, "replace-cross"), (3, "replace")])[0]
        remote = {path.relative_to(self.root).as_posix(): p.describe(self.root, path)
                  for path in (self.batch, self.batch.with_name("rss.xml"))}
        for mode, removable in [("unseen", False), ("automatic", False), ("manual", True),
                                ("screened", True), ("published", True)]:
            with self.subTest(mode=mode):
                state = d.new_state(); state["last_rss_batch"] = "2026-10-22T04:00:00+00:00"
                if mode in {"automatic", "manual"}:
                    state["pending_versions"][paper["versioned_id"]] = {"paper": paper, "retry": mode}
                elif mode in {"screened", "published"}:
                    field = "screened_versions" if mode == "screened" else "digested_versions"
                    state[field]["2610.16979v1"] = {}
                deletes = retention_deletions(self.root, state, remote)
                self.assertEqual(set(remote) if removable else set(), {x["path"] for x in deletes})
