"""Offline transport tests against a real bare Git remote; papers are synthetic."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_durable_runs import fixture_run
from test_reliability import d

SPEC = importlib.util.spec_from_file_location("publication", Path(d.__file__).with_name("publication.py"))
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()


class IndexTests(unittest.TestCase):
    def test_index_preserves_prose_and_weekly_entries(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = root / "runtime/runs/20261011"
            d.atomic_write_json(run / "selected.json", {"paper_ids": ["2610.00001v1"]})
            d.atomic_write_text(root / "digests/2026-10-11/README.md", "Synthetic digest")
            text = ("# Archive\n\n## 日报与周报\n\n"
                    "每日检查，有符合标准的新内容才出刊；零入选日只保存筛选记录。\n\n"
                    "- [2026-10-09｜日报（0 篇）](digests/2026-10-09/README.md)\n"
                    "- [2026-08-31—2026-09-06｜周报](digests/2026-09-06/README.md)\n\n"
                    "Earlier editions use their original rules.\n\n## Skill\n\nKeep.\n")
            index = p.update_index(root, run / "prepared.json", run / "selected.json", text).read_text(encoding="utf-8")
            self.assertIn("每日检查，有符合标准的新内容才出刊；零入选日只保存筛选记录。", index)
            self.assertIn("Earlier editions use their original rules.", index)
            self.assertIn("2026-08-31—2026-09-06｜周报", index)
            self.assertIn("2026-10-11｜日报（1 篇）", index)
            self.assertNotIn("日报（0 篇）", index)
            self.assertTrue(index.endswith("## Skill\n\nKeep.\n"))

    def test_reader_index_omits_screening_and_does_not_restore_unlisted_editions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = root / "runtime/runs/20261011"
            d.atomic_write_json(run / "selected.json", {"paper_ids": ["2610.00001v1"]})
            d.atomic_write_text(root / "digests/2026-10-11/README.md",
                                "# 搜广推论文速递｜2026-10-11｜Topic\n")
            d.atomic_write_text(root / "digests/2026-10-11/SCREENING.md", "Internal screening")
            d.atomic_write_text(root / "digests/2026-09-06/README.md", "Archived weekly digest")
            for heading in ("## 论文解读", "## 日报与周报"):
                with self.subTest(heading=heading):
                    text = (f"# Archive\n\n{heading}\n\n"
                            "- [2026-10-09｜Earlier](digests/2026-10-09/README.md)"
                            " · [来源覆盖与筛选记录](digests/2026-10-09/SCREENING.md)\n"
                            "\n## About\n\nKeep this section.\n")
                    index = p.update_index(root, run / "prepared.json", run / "selected.json",
                                           text).read_text(encoding="utf-8")
                    self.assertIn("## 论文解读", index)
                    self.assertIn("2026-10-11｜Topic（1 篇）", index)
                    self.assertIn("[2026-10-09｜Earlier](digests/2026-10-09/README.md)", index)
                    self.assertNotIn("SCREENING.md", index)
                    self.assertNotIn("2026-09-06", index)
                    self.assertTrue(index.endswith("## About\n\nKeep this section.\n"))
                    self.assertTrue((root / "digests/2026-10-11/SCREENING.md").is_file())


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.remote = self.base / "remote.git"
        self.root = self.base / "work"
        self.root.mkdir()
        git(self.base, "init", "--bare", str(self.remote))
        git(self.remote, "config", "core.autocrlf", "false")
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "config", "user.name", "Offline Fixture")
        git(self.root, "config", "core.autocrlf", "false")
        git(self.root, "remote", "add", "origin", str(self.remote))
        d.atomic_write_json(self.root / "runtime/state.json", d.new_state())
        d.atomic_write_text(self.root / "README.md", "# Fixture\n\n## 日报与周报\n\n## Skill\n\nKeep this section.\n")
        git(self.root, "add", "runtime/state.json", "README.md")
        git(self.root, "commit", "-m", "initial state")
        git(self.root, "push", "origin", "main")
        self.repo = p.GitRepository(self.root, "origin", "main")

    def fixture(self):
        run, report, _, _ = fixture_run(self.root)
        # Exercise normal generation, including the derived root index.
        (run / "publication-manifest.json").unlink(missing_ok=True)
        (run / "receipt.json").unlink(missing_ok=True)
        return run, report

    def clone(self, name="recovered"):
        root = self.base / name
        git(self.base, "clone", "-c", "core.autocrlf=false", "--branch", "main", str(self.remote), str(root))
        git(root, "config", "user.email", "fixture@example.invalid")
        git(root, "config", "user.name", "Offline Fixture")
        git(root, "config", "core.autocrlf", "false")
        return root, p.GitRepository(root, "origin", "main")

    def test_capture_checkpoint_requires_no_state_and_commits_only_explicit_files(self):
        batch = self.root / "runtime/batches/2026-10-02/batch.json"
        d.atomic_write_json(batch, {"announcement_at": "2026-10-02", "papers": []})
        d.atomic_write_text(batch.with_name("rss.xml"), "<rss/>")
        (self.root / "unrelated.txt").write_text("not part of this task")
        git(self.root, "add", "unrelated.txt")
        before = self.repo.state(self.repo.fetch())
        (self.root / "runtime/state.json").unlink()
        result = p.transact(self.repo, "checkpoint", batch=batch)
        tree = p.entries(self.repo.tree(result["commit"]), result["commit"])
        self.assertIn("runtime/batches/2026-10-02/rss.xml", tree)
        self.assertNotIn("unrelated.txt", tree)
        self.assertEqual(before, self.repo.state(result["commit"]))
        self.assertEqual("unrelated.txt", git(self.root, "diff", "--cached", "--name-only"))

    def test_publish_one_atomic_commit_and_repeat_without_duplicate_commit(self):
        run, report = self.fixture()
        metadata_path = run / "reviews/2609.00001v1.json"
        metadata = d.load_json(metadata_path, {})
        metadata["short_title"] = "示例 [召回]：多兴趣检索"
        d.atomic_write_json(metadata_path, metadata)
        d.assemble(run / "prepared.json", report, run / "selected.json")
        initial = self.repo.fetch()
        result = p.publish(self.repo, run / "prepared.json")
        self.assertTrue(result["state_saved"])
        self.assertTrue(result["new_delivery"])
        self.assertEqual(("covered", 1, 0), (result["coverage_status"], result["pending_total"],
                                             result["manual_pending"]))
        self.assertEqual({"automatic": 1, "manual": 0}, result["pending_retries"])
        final = self.repo.fetch()
        self.assertEqual("1", git(self.root, "rev-list", "--count", f"{initial}..{final}"))
        remote_state = json.loads(self.repo.state(final))
        self.assertIn(run.name, remote_state["completed_runs"])
        self.assertIn("Keep this section", (self.root / "README.md").read_text())
        self.assertIn(r"示例 \[召回\]：多兴趣检索（1 篇）", (self.root / "README.md").read_text(encoding="utf-8"))
        published_report = self.repo.git("show", f"{final}:digests/2026-09-29/README.md").decode()
        self.assertTrue(published_report.startswith("# 搜广推论文速递｜2026-09-29｜示例 [召回]：多兴趣检索\n"))
        self.assertIn("[Synthetic fixture 1](https://arxiv.org/abs/2609.00001v1)", published_report)
        repeated = p.publish(self.repo, run / "prepared.json")
        self.assertEqual(final, repeated["commit"])
        self.assertTrue(repeated["already_complete"])
        self.assertFalse(repeated["new_delivery"])
        tree = p.entries(self.repo.tree(final), final)
        self.assertIn(f"runtime/runs/{run.name}/run.json", tree)
        self.assertNotIn(f"runtime/runs/{run.name}/receipt.json", tree)

    def test_fresh_clone_recovers_after_final_commit_without_pdf_or_new_commit(self):
        run, _ = self.fixture()
        base = self.repo.fetch()
        plan = p.make_plan(self.root, "complete", base, self.repo.tree(base),
                           remote_state=self.repo.state(base),
                           remote_readme=self.repo.git("show", f"{base}:README.md"),
                           prepared=run / "prepared.json")
        final_commit = self.repo.send(plan)
        # Simulate losing the successful push response before local readback.
        self.assertNotIn(run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])
        recovered, repo = self.clone()
        prepared = recovered / "runtime/runs" / run.name / "prepared.json"
        self.assertFalse((prepared.parent / "papers/2609.00001v1/source.pdf").exists())
        result = p.publish(repo, prepared)
        self.assertTrue(result["state_saved"])
        self.assertEqual(final_commit, result["commit"])
        self.assertIn(run.name, json.loads(repo.state(result["commit"]))["completed_runs"])

    def test_plan_does_not_advance_local_state_before_verified_readback(self):
        run, _ = self.fixture()
        before = (self.root / "runtime/state.json").read_bytes()
        base = self.repo.fetch()
        plan = p.make_plan(self.root, "complete", base, self.repo.tree(base),
            remote_state=self.repo.state(base), remote_readme=self.repo.git("show", f"{base}:README.md"),
            prepared=run / "prepared.json")
        self.assertEqual(before, (self.root / "runtime/state.json").read_bytes())
        final = self.repo.send(plan)
        self.assertEqual(before, (self.root / "runtime/state.json").read_bytes())
        result = p.verify_plan(self.root, plan, self.repo.confirm(final), final)
        self.assertTrue(result["state_saved"])
        self.assertIn(run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])

    def test_remote_state_conflict_does_not_overwrite_new_state(self):
        run, _ = self.fixture()
        other, other_repo = self.clone("other")
        state = d.read_state(other / "runtime/state.json")
        state["updated_at"] = "concurrent change"
        d.atomic_write_json(other / "runtime/state.json", state)
        git(other, "add", "runtime/state.json")
        git(other, "commit", "-m", "another state writer")
        git(other, "push", "origin", "main")
        remote = other_repo.fetch()
        with self.assertRaisesRegex(ValueError, "state changed"):
            p.publish(self.repo, run / "prepared.json")
        self.assertEqual(remote, self.repo.fetch())

    def test_stale_connector_plan_is_rejected_by_fast_forward_push(self):
        batch = self.root / "runtime/batches/2026-10-02/batch.json"
        d.atomic_write_json(batch, {"papers": []})
        d.atomic_write_text(batch.with_name("rss.xml"), "<rss/>")
        base = self.repo.fetch()
        plan = p.make_plan(self.root, "checkpoint", base, self.repo.tree(base), batch=batch)
        other, _ = self.clone("other")
        (other / "unrelated.txt").write_text("another writer")
        git(other, "add", "unrelated.txt")
        git(other, "commit", "-m", "concurrent unrelated commit")
        git(other, "push", "origin", "main")
        with self.assertRaises(subprocess.CalledProcessError):
            self.repo.send(plan)
        self.assertEqual("another writer", self.repo.git("show", f"{self.repo.fetch()}:unrelated.txt").decode())

    def test_connector_plan_verification_advances_only_after_exact_readback(self):
        run, _ = self.fixture()
        base = self.repo.fetch()
        plan = p.make_plan(self.root, "complete", base, self.repo.tree(base),
                           remote_state=self.repo.state(base),
                           remote_readme=self.repo.git("show", f"{base}:README.md"),
                           prepared=run / "prepared.json")
        published = self.repo.send(plan)
        tree = self.repo.confirm(published)
        wrong = {**tree, "commit_sha": "a" * 40}
        with self.assertRaisesRegex(ValueError, "exact (?:base )?commit"):
            p.verify_plan(self.root, plan, wrong, published)
        self.assertNotIn(run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])
        broken = {**tree, "tree": [x for x in tree["tree"] if x["path"] != "runtime/state.json"]}
        with self.assertRaisesRegex(ValueError, "Remote bytes"):
            p.verify_plan(self.root, plan, broken, published)
        self.assertNotIn(run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])
        result = p.verify_plan(self.root, plan, tree, published)
        self.assertTrue(result["state_saved"])
        self.assertNotIn("next_phase", result)
        self.assertIn(run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])

    def test_prepared_checkpoint_contains_source_paths_without_publishing_state(self):
        run, _ = self.fixture()
        batch = self.root / "runtime/batches/2026-10-02/batch.json"
        d.atomic_write_json(batch, {"papers": []})
        prepared = d.load_json(run / "prepared.json", {})
        prepared["source_paths"] = [batch.relative_to(self.root).as_posix()]
        d.atomic_write_json(run / "prepared.json", prepared)
        result = p.transact(self.repo, "checkpoint", prepared=run / "prepared.json")
        tree = p.entries(self.repo.tree(result["commit"]), result["commit"])
        self.assertIn(batch.relative_to(self.root).as_posix(), tree)
        self.assertIn(f"runtime/runs/{run.name}/selected.json", tree)
        self.assertIn(f"runtime/runs/{run.name}/reviews/2609.00001v1.md", tree)
        self.assertFalse(any("/papers/" in name for name in tree))
        self.assertNotIn(f"runtime/runs/{run.name}/papers/2609.00001v1/source.pdf", tree)
        self.assertEqual({}, json.loads(self.repo.state(result["commit"]))["completed_runs"])

    def test_local_paper_evidence_never_enters_checkpoint_or_complete(self):
        run, report = self.fixture()
        prepared = run / "prepared.json"
        local = run / "papers/2609.00002v1/screening.txt"
        d.atomic_write_text(local, "Private full text")
        selected = p.read_json(run / "selected.json")
        selected["decisions"]["2609.00002v1"] = {
            "status": "excluded", "stage": "fulltext", "gate": "company",
            "reason": "University authors", "read_status": "available",
            "source": {"path": local.relative_to(run).as_posix(), "locator": "p.1",
                       "sha256": hashlib.sha256(local.read_bytes()).hexdigest()}}
        d.atomic_write_json(run / "selected.json", selected)
        d.assemble(prepared, report, run / "selected.json")
        first = p.transact(self.repo, "checkpoint", prepared=prepared)
        final = p.publish(self.repo, prepared)
        for item in (first, final):
            paths = p.entries(self.repo.tree(item["commit"]), item["commit"])
            self.assertFalse(any("/papers/" in x and not x.endswith("/review-evidence.json") for x in paths))
        manifest = p.read_json(run / "publication-manifest.json")
        self.assertFalse(any(x["path"].endswith(".txt") for x in manifest["files"]))
        self.assertTrue(local.exists())
        clone, repo = self.clone()
        restored = clone / prepared.relative_to(self.root)
        self.assertTrue(p.publish(repo, restored)["already_complete"])
        selection = restored.with_name("selected.json")
        d.restore_review_evidence(clone, restored, selection)
        self.assertTrue((restored.parent / "papers/2609.00001v1/manifest.json").is_file())
        self.assertFalse(list((restored.parent / "papers").rglob("*.txt")))
        digest = clone / report.relative_to(self.root)
        before = (clone / "runtime/state.json").read_bytes()
        preview = d.finish(clone, restored, digest, selection, preview=True)
        self.assertFalse(p.read_json(preview)["published"])
        self.assertEqual(digest, d.assemble(restored, None, selection))
        self.assertEqual(report.read_bytes(), digest.read_bytes())
        self.assertEqual(before, (clone / "runtime/state.json").read_bytes())
        d.atomic_write_json(selection, {"paper_ids": []})
        with self.assertRaises(ValueError):
            d.restore_review_evidence(clone, restored, selection)
        with self.assertRaises(ValueError):
            d.assemble(restored, None, selection)

    def test_restored_preview_uses_the_published_release_and_rechecks_its_receipt(self):
        from unittest.mock import patch
        run, _ = self.fixture()
        p.publish(self.repo, run / "prepared.json")
        root, _ = self.clone()
        prepared = root / run.relative_to(self.root) / "prepared.json"
        selected = prepared.with_name("selected.json")
        d.restore_review_evidence(root, prepared, selected)
        # A later validator can preview the old edition, but cannot publish it again.
        with patch("edition.release_identity", return_value={"version": "99.0.0", "fingerprint": "other"}):
            digest = d.assemble(prepared, None, selected)
            report = d.finish(root, prepared, digest, selected, preview=True)
            self.assertEqual(p.read_json(prepared)["skill"], p.read_json(report)["skill"])
        manifest = prepared.parent / "papers/2609.00001v1/manifest.json"
        evidence = manifest.with_name("review-evidence.json")
        state = root / "runtime/state.json"
        for path in (prepared, selected, manifest, evidence, state, prepared.with_name("publication-manifest.json")):
            with self.subTest(path=path.name):
                saved = path.read_bytes()
                data = p.read_json(path)
                if path == state:
                    data["completed_runs"][run.name]["publication_manifest_sha256"] = "0" * 64
                else:
                    data["unexpected_edit"] = True
                d.atomic_write_json(path, data)
                with self.assertRaises(ValueError):
                    d.assemble(prepared, None, selected)
                path.write_bytes(saved)

    def test_uncommitted_restoration_flag_cannot_skip_local_byte_checks(self):
        run, _ = self.fixture()
        paper = run / "papers/2609.00001v1"
        manifest = paper / "manifest.json"
        d.atomic_write_json(manifest, {**p.read_json(manifest), "restored_from_verified_run": True})
        (paper / "source.pdf").write_bytes(b"unreviewed bytes")
        with self.assertRaises(ValueError):
            d.assemble(run / "prepared.json", None, run / "selected.json")
        with self.assertRaises(ValueError):
            p.publish(self.repo, run / "prepared.json")
        (paper / "first-page.txt").unlink()
        with self.assertRaises(ValueError):
            d.assemble(run / "prepared.json", None, run / "selected.json")

    def test_checkpoint_rejects_explicit_and_indirect_private_inputs(self):
        run, _ = self.fixture()
        base = self.repo.fetch()
        for name in ("first-page.txt", "screening.txt", "source.pdf", "screening.json", "manifest.json"):
            cache = run / "papers/2609.00001v1" / name
            if not cache.exists():
                d.atomic_write_text(cache, "private")
            with self.subTest(name=name), self.assertRaises(ValueError):
                p.make_plan(self.root, "checkpoint", base, self.repo.tree(base), paths=[cache])
        prepared = p.read_json(run / "prepared.json")
        prepared["source_paths"] = [(run / "papers/2609.00001v1/first-page.txt").relative_to(self.root).as_posix()]
        d.atomic_write_json(run / "prepared.json", prepared)
        for phase in ("checkpoint", "complete"):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                p.make_plan(self.root, phase, base, self.repo.tree(base),
                            remote_state=self.repo.state(base), remote_readme=(self.root / "README.md").read_bytes(),
                            prepared=run / "prepared.json")

    def test_contacts_in_review_notes_block_both_transports(self):
        run, report = self.fixture()
        selected = p.read_json(run / "selected.json")
        selected["evidence"]["2609.00001v1"]["company_evidence"] = "Page 1: fixture@example.invalid"
        d.atomic_write_json(run / "selected.json", selected)
        d.assemble(run / "prepared.json", report, run / "selected.json")
        base = self.repo.fetch()
        for phase in ("checkpoint", "complete"):
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, "email"):
                p.make_plan(self.root, phase, base, self.repo.tree(base),
                            remote_state=self.repo.state(base), remote_readme=(self.root / "README.md").read_bytes(),
                            prepared=run / "prepared.json")

    def test_index_uses_exact_remote_readme_when_local_readme_is_missing(self):
        history = ("# Existing digest archive\n\nScope must remain.\n\n## 日报与周报\n\n"
                   "每日检查，有符合标准的新内容才出刊；零入选日只保存筛选记录。\n\n"
                   "- [2026-09-25｜日报（4 篇）](digests/2026-09-25/README.md)\n"
                   "- [2026-08-31—2026-09-06｜周报](digests/2026-09-06/README.md)\n\n"
                   "Older editions keep their original selection rules.\n"
                   "## Skill\n\nKeep this section.\n\n## 入选标准\n\nKeep this too.\n")
        (self.root / "README.md").write_text(history, encoding="utf-8", newline="\n")
        git(self.root, "add", "README.md")
        git(self.root, "commit", "-m", "existing archive")
        git(self.root, "push", "origin", "main")
        run, _ = self.fixture()
        (self.root / "README.md").unlink()
        result = p.publish(self.repo, run / "prepared.json")
        published = self.repo.git("show", f"{result['commit']}:README.md").decode()
        self.assertIn("2026-09-25｜日报（4 篇）", published)
        self.assertIn("2026-08-31—2026-09-06｜周报", published)
        self.assertIn("2026-09-29｜Synthetic fixture 1（1 篇）", published)
        self.assertIn("每日检查，有符合标准的新内容才出刊；零入选日只保存筛选记录。", published)
        self.assertIn("Older editions keep their original selection rules.", published)
        self.assertTrue(published.startswith("# Existing digest archive\n\nScope must remain."))
        self.assertTrue(published.endswith("## 入选标准\n\nKeep this too.\n"))

    def test_complete_plan_retry_uses_base_readme_and_rejects_wrong_readback(self):
        run, _ = self.fixture()
        base = self.repo.fetch()
        args = (self.root, "complete", base, self.repo.tree(base))
        kwargs = {"remote_state": self.repo.state(base), "prepared": run / "prepared.json"}
        before = self.repo.git("show", f"{base}:README.md")
        local_before = (self.root / "README.md").read_bytes()
        with self.assertRaisesRegex(ValueError, "requires README bytes"):
            p.make_plan(*args, **kwargs)
        with self.assertRaisesRegex(ValueError, "Remote README"):
            p.make_plan(*args, remote_readme=b"another revision", **kwargs)
        self.assertEqual(local_before, (self.root / "README.md").read_bytes())
        first = p.make_plan(*args, remote_readme=before, **kwargs)
        # An unsuccessful upload leaves generated files locally. The retry is
        # derived from the same remote base rather than those working files.
        (self.root / "README.md").write_text("unrelated local replacement")
        second = p.make_plan(*args, remote_readme=before, **kwargs)
        self.assertEqual(first, second)
        self.assertIn("Keep this section.", (self.root / "README.md").read_text())

    def test_zero_selection_commits_screening_and_state_without_digest_or_index(self):
        run, report = self.fixture()
        selection = d.load_json(run / "selected.json", {})
        selection["paper_ids"] = []
        selection["evidence"] = {}
        selection["decisions"]["2609.00001v1"] = {
            "status": "excluded", "stage": "abstract", "gate": "off_topic", "reason": "Unrelated synthetic task"}
        d.atomic_write_json(run / "selected.json", selection)
        report.unlink()
        self.assertIsNone(d.assemble(run / "prepared.json", None, run / "selected.json"))
        base = self.repo.fetch()
        before_readme = self.repo.git("show", f"{base}:README.md")
        plan = p.make_plan(self.root, "complete", base, self.repo.tree(base),
            remote_state=self.repo.state(base), prepared=run / "prepared.json")
        planned_paths = {x["path"] for x in plan["files"]}
        self.assertFalse(any(path.startswith("digests/") for path in planned_paths))
        self.assertNotIn("README.md", planned_paths)
        final = self.repo.send(plan)
        result = p.verify_plan(self.root, plan, self.repo.confirm(final), final)
        self.assertEqual("not_needed", result["delivery_status"])
        self.assertIsNone(result["digest_path"])
        self.assertTrue(result["state_saved"])
        self.assertEqual(before_readme, self.repo.git("show", f"{final}:README.md"))
        remote_state = json.loads(self.repo.state(final))
        self.assertIn("2609.00001v1", remote_state["screened_versions"])
        self.assertEqual({}, remote_state["digested_versions"])
        self.assertEqual(final, p.publish(self.repo, run / "prepared.json")["commit"])

    def test_completed_run_does_not_overwrite_a_later_index(self):
        run, _ = self.fixture()
        p.publish(self.repo, run / "prepared.json")
        other, _ = self.clone("later-index")
        with (other / "README.md").open("a", encoding="utf-8") as handle:
            handle.write("\nLater editorial note.\n")
        git(other, "add", "README.md")
        git(other, "commit", "-m", "later index")
        git(other, "push", "origin", "main")
        latest = self.repo.fetch()
        result = p.publish(self.repo, run / "prepared.json")
        self.assertEqual(latest, result["commit"])
        self.assertIn("Later editorial note.", self.repo.git("show", f"{latest}:README.md").decode())

    def test_preview_cannot_be_published(self):
        run, _ = self.fixture()
        prepared = d.load_json(run / "prepared.json", {})
        prepared["replay"] = True
        d.atomic_write_json(run / "prepared.json", prepared)
        before = self.repo.fetch()
        with self.assertRaisesRegex(ValueError, "preview-only"):
            p.publish(self.repo, run / "prepared.json")
        self.assertEqual(before, self.repo.fetch())


if __name__ == "__main__":
    unittest.main()

