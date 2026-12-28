"""Offline regression cases; every paper and remote tree here is synthetic."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from PIL import Image

from test_reliability import d, PAPER
from test_sources import RSS_ITEM

UTC = timezone.utc


def fixture_run(root, coverage="covered"):
    state = d.new_state()
    d.atomic_write_json(d.Paths(root, "").state, state)
    run = d.Paths(root, "20260929").run_dir
    run.mkdir(parents=True)
    skill = d.release_identity(Path(d.__file__).parent.parent)
    papers = [{"arxiv_id": f"2609.0000{i}", "versioned_id": f"2609.0000{i}v1",
               "title": f"Synthetic fixture {i}", "abstract": "Synthetic offline fixture.",
               "authors": ["Fixture"], "categories": ["cs.IR"],
               "abs_url": f"https://arxiv.org/abs/2609.0000{i}v1",
               "pdf_url": f"https://arxiv.org/pdf/2609.0000{i}v1",
               "html_url": f"https://arxiv.org/html/2609.0000{i}v1"} for i in (1, 2, 3)]
    prepared = {"schema_version": 3, "candidates": papers,
                "skill": {"version": skill["version"], "fingerprint": skill["fingerprint"]},
                "state_sha256": d.json_hash(state),
                "window": {"start": "2026-09-28T05:00:00+00:00", "end": "2026-09-29T05:00:00+00:00"},
                "coverage": {"status": coverage, "rss_batch": "2026-09-29T04:00:00+00:00", "rss_batch_complete": True}}
    selected = {"paper_ids": [papers[0]["versioned_id"]], "decisions": {
        papers[0]["versioned_id"]: {"status": "selected", "stage": "fulltext", "reason": "Synthetic qualifying evidence"},
        papers[1]["versioned_id"]: {"status": "excluded", "stage": "abstract", "gate": "off_topic", "reason": "Synthetic unrelated task"},
        papers[2]["versioned_id"]: {"status": "pending", "stage": "fulltext", "retry": "automatic", "reason": "Synthetic source unavailable"}},
        "evidence": {papers[0]["versioned_id"]: {"large_tech_company": "yes", "company": "Fixture platform",
            "company_evidence": "Synthetic PDF page 1", "online_ab": "yes", "online_ab_evidence": "Synthetic section 5 experiment"}}}
    d.atomic_write_json(run / "prepared.json", prepared)
    d.atomic_write_json(run / "selected.json", selected)
    d.atomic_write_json(run / "state-before.json", state)
    key = papers[0]["versioned_id"]
    directory = run / "papers" / key
    directory.mkdir(parents=True)
    for name in ("source.pdf", "source.txt", "first-page.txt"):
        (directory / name).write_text("Synthetic source bytes")
    for field, name, locator in (("company_source", "first-page.txt", "Page 1 affiliations"),
                                 ("online_ab_source", "source.txt", "Section 5 production experiment")):
        selected["evidence"][key][field] = {"path": f"papers/{key}/{name}", "locator": locator,
            "sha256": hashlib.sha256((directory / name).read_bytes()).hexdigest()}
    d.atomic_write_json(run / "selected.json", selected)
    source = {"pdf_path": str(directory / "source.pdf"), "markdown_path": str(directory / "source.txt"),
              "industry_signals": {"first_page_path": str(directory / "first-page.txt")}}
    hashes = d.source_hashes(source)
    figure = d.Paths(root, run.name).digest.parent / "assets" / f"{key}-overview.png"
    figure.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(figure)
    d.atomic_write_json(directory / "manifest.json",
                        {**source, "status": "visual_review_passed", "source_hashes": hashes,
                         "visual_review": {"source_hashes": hashes},
                         "selected_figures": [{"path": str(figure.resolve()), "page": 1, "clip": [0, 0, 8, 8],
                                               "caption": "合成架构图", "source": "PDF Figure on page 1"}]})
    d.atomic_write_json(run / "reviews" / f"{key}.json", {"affiliations": ["Fixture"], "direction": "推荐精排",
        "keywords": ["测试", "机制", "证据"], "abstract_translation": "这是一份离线合成测试，不是实际论文。",
        "reading_guide": {"priority": 1, "problem": "合成测试问题", "increment": "合成测试方法",
                          "production_change": "没有真实生产实验"}})
    d.atomic_write_text(run / "reviews" / f"{key}.md", "合成测试内容。\n\n## 问题与洞察\n\n合成问题。\n\n## 关键方法\n\n" + f"![合成架构图](assets/{key}-overview.png)\n\n"
                        + "合成方法说明。" * 80
                        + "\n\n## 线上收益\n\n无真实实验。\n")
    digest = d.assemble(run / "prepared.json", None, run / "selected.json")
    manifest_path = d.publication_manifest(root, run / "prepared.json", run / "selected.json", digest)
    manifest = d.load_json(manifest_path, {})
    commit = "b" * 40
    tree = {"commit_sha": commit, "tree": [{**x, "type": "blob"} for x in manifest["files"]]}
    receipt = run / "receipt.json"
    d.atomic_write_json(receipt, d.verify_publication(root, manifest, tree, commit))
    return run, digest, manifest, receipt


class DurableRunTests(unittest.TestCase):
    def transition(self, root, run, manifest, **overrides):
        state = d.read_state(d.Paths(root, "").state)
        prepared = d.load_json(run / "prepared.json", {})
        decisions = d.read_screening(prepared, run / "selected.json")
        args = {"run_id": run.name, "digest_path": manifest["digest_path"],
                "manifest_hash": d.json_hash(manifest), "completed_at": "2026-09-29T06:00:00+00:00"}
        args.update(overrides)
        return d.complete_run(state, prepared, decisions, **args)

    def test_transition_is_pure_and_repeated_completion_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root)
            state_path = d.Paths(root, "").state
            original = state_path.read_bytes()
            new_state, report = self.transition(root, run, manifest)
            self.assertEqual(original, state_path.read_bytes())
            self.assertFalse((run / "run.json").exists())
            self.assertIn("2609.00001v1", new_state["digested_versions"])
            self.assertIn("2609.00002v1", new_state["screened_versions"])
            self.assertNotIn("2609.00003v1", new_state["screened_versions"])
            self.assertIn("2609.00003v1", new_state["pending_versions"])
            prepared = d.load_json(run / "prepared.json", {})
            decisions = d.read_screening(prepared, run / "selected.json")
            again, second = d.complete_run(new_state, prepared, decisions, run_id=run.name,
                digest_path=manifest["digest_path"], manifest_hash=d.json_hash(manifest),
                completed_at="2026-10-01T06:00:00+00:00")
            self.assertEqual(new_state, again)
            self.assertEqual(report, second)
            again["pending_versions"].clear()
            second["counts"]["selected"] = 99
            self.assertEqual(1, len(new_state["pending_versions"]))
            self.assertEqual(1, new_state["completed_runs"][run.name]["counts"]["selected"])
            with self.assertRaisesRegex(ValueError, "different inputs"):
                d.complete_run(new_state, prepared, decisions, run_id=run.name,
                    digest_path=manifest["digest_path"], manifest_hash="different",
                    completed_at="2026-10-01T06:00:00+00:00")

    def test_screening_matches_committed_queue_at_retry_limit_and_after_wake(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run, digest, _, _ = fixture_run(root)
            prepared = d.load_json(run / "prepared.json", {})
            paper = prepared["candidates"][-1]
            key = paper["versioned_id"]
            selections = (run / "selected.json").read_bytes()
            prior = d.new_state()
            prior["pending_versions"]["2609.99999v1"] = {
                "paper": {"versioned_id": "2609.99999v1"}, "decision": {"retry": "manual"}}
            for attempts, wake, manual in ((2, False, 1), (3, False, 2), (4, True, 1)):
                with self.subTest(attempts=attempts, wake=wake):
                    prior["pending_versions"][key] = {
                        "paper": paper, "retry": "manual" if wake else "automatic", "attempts": attempts}
                    prepared.update(state_sha256=d.json_hash(prior), intake={key: {}} if wake else {})
                    d.atomic_write_json(run / "prepared.json", prepared)
                    d.atomic_write_json(run / "state-before.json", prior)
                    d.atomic_write_json(root / "runtime/state.json", prior)
                    d.assemble(run / "prepared.json", digest, run / "selected.json")
                    manifest = d.publication_manifest(root, run / "prepared.json", run / "selected.json", digest)
                    state, report = self.transition(root, run, d.load_json(manifest, {}))
                    self.assertEqual((2, manual), (report["pending_total"], report["manual_pending"]))
                    text = (run / "SCREENING.md").read_text(encoding="utf-8")
                    self.assertEqual(text, (digest.parent / "SCREENING.md").read_text(encoding="utf-8"))
                    self.assertIn("本轮待核实：1 篇", text)
                    self.assertIn(f"累计待核实：2 篇（自动重试 {2-manual} 篇，人工复核 {manual} 篇）", text)
                    self.assertIn("后续处理：" + state["pending_versions"][key]["retry"], text)
                    self.assertEqual(manual == 2, "连续 4 次" in text)
                    self.assertEqual(selections, (run / "selected.json").read_bytes())

    def test_reject_stale_reader_screening_and_wrong_state_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run, digest, _, _ = fixture_run(root)
            public = digest.parent / "SCREENING.md"
            d.atomic_write_text(public, "stale")
            for missing in (False, True):
                if missing:
                    public.unlink()
                with self.assertRaisesRegex(ValueError, "Screening record missing or stale"):
                    d.publication_manifest(root, run / "prepared.json", run / "selected.json", digest)
            d.atomic_write_json(run / "state-before.json", dict(d.new_state(), wrong=True))
            with self.assertRaisesRegex(ValueError, "State snapshot differs"):
                d.assemble(run / "prepared.json", digest, run / "selected.json")

    def test_zero_selected_saves_screening_without_digest_or_index(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, _, _ = fixture_run(root)
            shutil.rmtree(root / "digests")
            d.atomic_write_text(root / "README.md", "Existing index")
            value = d.load_json(run / "selected.json", {})
            value["paper_ids"] = []
            value["evidence"] = {}
            value["decisions"]["2609.00001v1"] = {
                "status": "excluded", "stage": "abstract", "gate": "off_topic", "reason": "Synthetic unrelated task"}
            d.atomic_write_json(run / "selected.json", value)
            digest = d.assemble(run / "prepared.json", None, run / "selected.json")
            self.assertIsNone(digest)
            self.assertFalse((root / "digests").exists())
            self.assertTrue((run / "SCREENING.md").is_file())
            manifest = d.load_json(d.publication_manifest(root, run / "prepared.json", run / "selected.json", None), {})
            self.assertIsNone(manifest["digest_path"])
            self.assertNotIn("README.md", [entry["path"] for entry in manifest["files"]])
            self.assertFalse(any(entry["path"].startswith("digests/") for entry in manifest["files"]))
            self.assertEqual("Existing index", (root / "README.md").read_text())
            state, report = self.transition(root, run, manifest)
            self.assertEqual({}, state["digested_versions"])
            self.assertEqual(2, len(state["screened_versions"]))
            self.assertEqual("not_needed", report["delivery_status"])
            self.assertEqual("pending", report["screening_status"])
            preview = d.finish(root, run / "prepared.json", None, run / "selected.json", preview=True)
            self.assertIsNone(d.load_json(preview, {})["digest_sha256"])

    def test_selected_without_a_completed_digest_cannot_disappear_from_queue(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root)
            before = d.Paths(root, "").state.read_bytes()
            with self.assertRaisesRegex(ValueError, "require a completed digest"):
                self.transition(root, run, manifest, digest_path=None)
            self.assertEqual(before, d.Paths(root, "").state.read_bytes())

    def test_empty_covered_batch_and_failed_intake_have_distinct_results(self):
        for coverage, status in (("covered", "success"), ("limited", "partial")):
            with self.subTest(coverage=coverage), tempfile.TemporaryDirectory() as td:
                root = Path(td); run, _, _, _ = fixture_run(root, coverage)
                prepared = d.load_json(run / "prepared.json", {})
                prepared["candidates"] = []
                d.atomic_write_json(run / "prepared.json", prepared)
                d.atomic_write_json(run / "selected.json", {"paper_ids": [], "decisions": {}})
                self.assertIsNone(d.assemble(run / "prepared.json", None, run / "selected.json"))
                manifest = d.load_json(d.publication_manifest(root, run / "prepared.json", run / "selected.json", None), {})
                state, report = self.transition(root, run, manifest)
                self.assertEqual(status, report["status"])
                self.assertEqual(coverage, report["coverage_status"])
                self.assertEqual("not_needed", report["delivery_status"])
                self.assertEqual(0, report["pending_total"])
                self.assertEqual({}, state["digested_versions"])

    def test_limited_coverage_persists_gap_and_never_claims_complete_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root, "limited")
            state, report = self.transition(root, run, manifest)
            self.assertEqual("limited", report["coverage_status"])
            self.assertEqual("partial", report["status"])
            self.assertEqual(1, len(state["coverage_gaps"]))
            self.assertNotIn("last_covered_at", state)
            self.assertIn("last_discovery_at", state)

    def test_current_success_preserves_legacy_gap_and_covered_watermark(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root)
            state_path = d.Paths(root, "").state
            state = d.read_state(state_path)
            gap = {"id": "legacy-gap", "start": "2026-09-25T00:00:00+00:00",
                   "end": "2026-09-25T23:00:00+00:00", "reason": "Legacy announcement snapshot missing"}
            watermark = "2026-09-24T05:00:00+00:00"
            state.update(coverage_gaps=[gap], last_covered_at=watermark)
            d.atomic_write_json(state_path, state)
            prepared = d.load_json(run / "prepared.json", {})
            prepared.update(state_sha256=d.json_hash(state), open_coverage_gaps=[gap])
            d.atomic_write_json(run / "prepared.json", prepared)
            selected = d.load_json(run / "selected.json", {})
            selected["decisions"]["2609.00003v1"] = {
                "status": "excluded", "stage": "abstract", "gate": "off_topic", "reason": "Synthetic unrelated task"}
            d.atomic_write_json(run / "selected.json", selected)
            final_state, report = self.transition(root, run, manifest)
            self.assertEqual("success", report["status"])
            self.assertEqual("covered", report["coverage_status"])
            self.assertEqual("limited", report["historical_coverage_status"])
            self.assertEqual("complete", report["screening_status"])
            self.assertEqual([gap], final_state["coverage_gaps"])
            self.assertEqual([gap], report["open_coverage_gaps"])
            self.assertEqual(watermark, final_state["last_covered_at"])
            self.assertEqual(prepared["window"]["end"], final_state["last_discovery_at"])

    def test_manual_pending_keeps_evidence_and_is_not_reported_as_complete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root)
            value = d.load_json(run / "selected.json", {})
            value["decisions"]["2609.00003v1"].update(retry="manual", reason="Version stamp needs visual identity review")
            d.atomic_write_json(run / "selected.json", value)
            prepared = d.load_json(run / "prepared.json", {})
            requested_at = "2026-09-29T05:30:00+00:00"
            prepared["intake"] = {"2609.00003v1": {"requested_at": requested_at}}
            d.atomic_write_json(run / "prepared.json", prepared)
            new_state, _ = self.transition(root, run, manifest)
            pending = new_state["pending_versions"]["2609.00003v1"]
            self.assertEqual("manual", pending["retry"])
            self.assertEqual(requested_at, pending["intake_requested_at"])
            prepared.update(candidates=[], state_sha256=d.json_hash(new_state), deferred_pending=["2609.00003v1"])
            later_state, report = d.complete_run(new_state, prepared, {}, run_id="20260930", digest_path=None,
                manifest_hash="later-run", completed_at="2026-09-30T06:00:00+00:00")
            self.assertEqual(pending, later_state["pending_versions"]["2609.00003v1"])
            self.assertEqual(0, report["counts"]["pending"])
            self.assertEqual(1, report["pending_total"])
            self.assertEqual(1, report["manual_pending"])
            self.assertEqual("pending", report["screening_status"])

    def test_finish_only_previews_and_never_changes_durable_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, digest, _, _ = fixture_run(root)
            state_path = d.Paths(root, "").state; before = state_path.read_bytes()
            with self.assertRaisesRegex(ValueError, "preview-only"):
                d.finish(root, run / "prepared.json", digest, run / "selected.json")
            report = d.load_json(d.finish(root, run / "prepared.json", digest, run / "selected.json", preview=True), {})
            self.assertFalse(report["state_updated"])
            self.assertFalse(report["published"])
            self.assertEqual(before, state_path.read_bytes())

    def test_retried_pending_preserves_consumed_enqueue_request(self):
        state = d.new_state()
        requested_at = "2026-09-28T05:00:00+00:00"
        state["pending_versions"][PAPER["versioned_id"]] = {
            "paper": PAPER, "retry": "automatic", "attempts": 1,
            "intake_requested_at": requested_at,
            "decision": {"status": "pending", "stage": "fulltext", "retry": "automatic", "reason": "Timeout"}}
        prepared = {"candidates": [PAPER], "state_sha256": d.json_hash(state), "coverage": {"status": "covered"},
                    "window": {"start": "2026-09-28T05:00:00+00:00", "end": "2026-09-29T05:00:00+00:00"}}
        decisions = {PAPER["versioned_id"]: {"status": "pending", "stage": "fulltext", "retry": "manual",
                                            "reason": "Downloaded source needs identity review"}}
        updated, _ = d.complete_run(state, prepared, decisions, run_id="20260929", digest_path=None,
            manifest_hash="retry-run", completed_at="2026-09-29T06:00:00+00:00")
        pending = updated["pending_versions"][PAPER["versioned_id"]]
        self.assertEqual(2, pending["attempts"])
        self.assertEqual(requested_at, pending["intake_requested_at"])
        self.assertEqual("manual", pending["retry"])

    def test_concurrent_state_change_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, manifest, _ = fixture_run(root)
            path = d.Paths(root, "").state; state = d.read_state(path); state["other_run"] = "new"
            d.atomic_write_json(path, state); before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "state changed"):
                self.transition(root, run, manifest)
            self.assertEqual(before, path.read_bytes())

    def test_corrupt_or_missing_state_never_becomes_bootstrap(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); path = d.Paths(root, "").state
            with self.assertRaisesRegex(ValueError, "missing"):
                d.read_state(path)
            d.atomic_write_text(path, "{truncated")
            with self.assertRaisesRegex(ValueError, "unreadable"):
                d.read_state(path)
            with self.assertRaisesRegex(ValueError, "already exists"):
                d.init_state(root, None, True)

    def test_wrong_or_truncated_remote_bytes_block_publication(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); _, _, manifest, _ = fixture_run(root)
            commit = "b" * 40
            tree = {"commit_sha": commit, "tree": [{**x, "type": "blob"} for x in manifest["files"]]}
            tree["tree"][0]["size"] -= 1
            with self.assertRaisesRegex(ValueError, "Remote bytes"):
                d.verify_publication(root, manifest, tree, commit)
            tree["truncated"] = True
            with self.assertRaisesRegex(ValueError, "complete recursive tree"):
                d.verify_publication(root, manifest, tree, commit)

    def test_failed_read_cannot_be_fulltext_exclusion(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, _, _ = fixture_run(root)
            path = run / "selected.json"; value = d.load_json(path, {})
            value["decisions"]["2609.00003v1"] = {"status": "excluded", "stage": "fulltext",
                "gate": "online_ab", "read_status": "unavailable", "reason": "download failed"}
            d.atomic_write_json(path, value)
            with self.assertRaisesRegex(ValueError, "otherwise pending"):
                d.read_screening(d.load_json(run / "prepared.json", {}), path)

    def test_exclusion_source_must_belong_to_paper_and_match_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, _, _ = fixture_run(root)
            path = run / "selected.json"; value = d.load_json(path, {})
            source = run / "papers/2609.00003v1/first-page.txt"; d.atomic_write_text(source, "University fixture")
            value["decisions"]["2609.00003v1"] = {"status": "excluded", "stage": "fulltext", "gate": "company",
                "read_status": "partial", "reason": "Only university authors", "source": {
                    "path": source.relative_to(run).as_posix(), "locator": "page 1",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}
            d.atomic_write_json(path, value)
            self.assertEqual("excluded", d.read_screening(d.load_json(run / "prepared.json", {}), path)["2609.00003v1"]["status"])
            source.write_text("changed")
            with self.assertRaisesRegex(ValueError, "hash"):
                d.read_screening(d.load_json(run / "prepared.json", {}), path)

    def test_archived_exclusions_still_require_scoped_paths_locators_and_valid_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "selected.json"
            key = "2609.00003v1"
            prepared = {"candidates": [{"versioned_id": key}]}
            source = {"path": f"papers/{key}/first-page.txt", "locator": "page 1", "sha256": "a" * 64}
            decision = {"status": "excluded", "stage": "fulltext", "gate": "company",
                        "read_status": "partial", "reason": "University authors", "source": source}
            value = {"paper_ids": [], "decisions": {key: decision}}
            d.atomic_write_json(path, value)
            self.assertEqual(value["decisions"], d.read_screening(prepared, path, archived=True))
            with self.assertRaises(ValueError):
                d.read_screening(prepared, path)
            for bad in ({"path": "papers/2609.00002v1/screening.txt"},
                        {"path": f"papers/{key}/../other/paper.txt"}, {"locator": "  "},
                        {"sha256": "b" * 63}, {"sha256": "z" * 64}):
                decision["source"] = {**source, **bad}
                d.atomic_write_json(path, value)
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    d.read_screening(prepared, path, archived=True)

    def test_unknown_math_macro_is_rejected_by_parser(self):
        self.assertTrue(d.lint_markdown_math(r"$\thisMacroDoesNotExist{x}$"))
        self.assertEqual([], d.lint_markdown_math(r"$\frac{x}{1+\exp(-x)}$"))

    def test_late_same_day_capture_is_offline_at_prepare(self):
        build = datetime(2026, 9, 29, 4, tzinfo=UTC)
        coverage = d.announcement_coverage([{"announcement_at": build.isoformat(), "skipped_days": [], "papers": [{"versioned_id": "2609.00001v1"}]}],
            {"last_rss_batch": "2026-09-28T04:00:18+00:00"},
            datetime(2026,9,28,23,tzinfo=UTC), datetime(2026,9,29,16,tzinfo=UTC))
        self.assertEqual("covered", coverage["status"])

    def test_complete_snapshot_repair_enqueues_candidates_before_closing_gap(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); state = d.new_state()
            state["coverage_gaps"] = [{"id": "gap", "start": "2026-09-14T00:00:00+00:00",
                "end": "2026-09-14T06:00:00+00:00", "reason": "missing batch"}]
            d.atomic_write_json(d.Paths(root, "").state, state)
            rss = root / "official-snapshot.xml"; rss.write_bytes(RSS_ITEM)
            d.repair_coverage(root, "gap", [rss])
            fixed = d.read_state(d.Paths(root, "").state)
            self.assertEqual([], fixed["coverage_gaps"])
            self.assertIn("2609.12345v1", fixed["pending_versions"])
            self.assertTrue((root / "runtime/coverage-repairs/gap/rss-000.xml").is_file())

    def test_replay_can_never_finalize_or_publish(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as replay:
            root = Path(td); run, _, _, _ = fixture_run(root)
            dest = Path(replay); d.init_state(dest, None, True)
            copied = d.replay_snapshot(dest, run / "prepared.json", "20260929")
            value = d.load_json(copied, {})
            self.assertTrue(value["replay"])
            self.assertEqual(d.load_json(run / "prepared.json", {})["candidates"], value["candidates"])
            shutil.copyfile(run / "selected.json", copied.parent / "selected.json")
            shutil.copytree(run / "reviews", copied.parent / "reviews")
            shutil.copytree(run / "papers", copied.parent / "papers")
            # A replay extracts its figures into its own workspace.
            assets = d.Paths(dest, "20260929").digest.parent / "assets"
            shutil.copytree(d.Paths(root, "20260929").digest.parent / "assets", assets)
            manifest_path = copied.parent / "papers/2609.00001v1/manifest.json"
            manifest = d.load_json(manifest_path, {})
            for figure in manifest["selected_figures"]:
                figure["path"] = str((assets / Path(figure["path"]).name).resolve())
            d.atomic_write_json(manifest_path, manifest)
            digest = d.assemble(copied, None, copied.parent / "selected.json")
            with self.assertRaisesRegex(ValueError, "preview-only"):
                d.publication_manifest(dest, copied, copied.parent / "selected.json", digest)
            with self.assertRaisesRegex(ValueError, "preview-only"):
                d.finish(dest, copied, digest, copied.parent / "selected.json")

    def test_pdf_screen_and_fallback_use_local_text_extraction(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); run, _, _, _ = fixture_run(root)
            prepared = d.load_json(run / "prepared.json", {})
            paper = prepared["candidates"][0]
            doc = pymupdf.open()
            for number in (1, 2):
                page = doc.new_page()
                page.insert_text((40, 20), "arXiv:" + paper["versioned_id"])
                page.insert_text((40, 60), paper["title"])
                page.insert_textbox(pymupdf.Rect(40, 60, 550, 800),
                                    ("Synthetic offline fixture. University fixture. " * 70) + f" Page {number}", fontsize=10)
            raw = doc.tobytes(); doc.close()
            shortlist = run / "shortlist.json"
            d.atomic_write_json(shortlist, {"paper_ids": [paper["versioned_id"]]})
            with patch("review.request_bytes", return_value=(raw, paper["pdf_url"], "application/pdf")):
                d.screen_candidates(run / "prepared.json", shortlist)
                directory = run / "papers" / paper["versioned_id"]
                result = d.pdf_to_markdown(paper, directory)
            self.assertIn(result["method"], {"pdf_poppler", "pdf_pymupdf_text"})
            self.assertEqual("awaiting_visual_review", result["status"])
            self.assertEqual(2, result["checks"]["page_count"])
            self.assertIn("University fixture", (directory / "first-page.txt").read_text())


if __name__ == "__main__":
    unittest.main()
