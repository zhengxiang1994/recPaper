"""Retention must preserve recovery inputs and commit deletions atomically."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_durable_runs import fixture_run
from test_publication import d, git, p
from retention import clean_paper_caches, deletion_path, retention_deletions, sync_deleted_files


class RetentionTests(unittest.TestCase):
    def test_only_untracked_generated_files_of_old_completed_runs_are_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            git(root, "init", "-b", "main")
            runs = root / "runtime/runs"
            state = d.new_state()
            state["completed_runs"] = {"20260927": {}, "20260928": {}, "20260929": {}, "20260929-r01": {}}
            paper = "papers/2609.12345v1"
            old = runs / "20260927" / paper
            for name in ("2609.12345v1.pdf", "screening.txt", "first-page.txt", "screening.json",
                         "paper.md", "paper-html-unverified.md", "page-1.png", "manifest.json"):
                d.atomic_write_text(old / name, "regenerable")
            keep = [runs / day / paper / "screening.txt" for day in
                    ("20260926", "20260928-r01", "20260929", "20260929-r01")]
            keep += [runs / "20260928" / paper / name for name in
                     ("review-evidence.json", "notes.md", "first-page.txt", "page-2.png", "manifest.json")]
            for path in keep:
                d.atomic_write_text(path, "keep me")
            git(root, "add", "-f", keep[-1].relative_to(root).as_posix())
            remote = {keep[-2].relative_to(root).as_posix(): {}}
            modified = [keep[-3].relative_to(root).as_posix()]
            self.assertEqual(8, clean_paper_caches(root, state, remote, modified))
            self.assertFalse(old.exists())
            self.assertTrue(all(path.read_bytes() == b"keep me" for path in keep))
            self.assertEqual(0, clean_paper_caches(root, state, remote, modified))

    def test_keeps_latest_unfinished_references_and_unconsumed_sources(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = d.new_state()
            state["completed_runs"] = {"20261001": {}, "20261002": {}}
            state["last_rss_batch"] = "2026-10-02T04:00:00+00:00"
            state["screened_versions"] = {"2610.00001v1": {}}
            data = {
                "runtime/state.json": state,
                "runtime/inbox/queued.json": {"keep": True},
                "runtime/runs/20261001/old.txt": "old",
                "runtime/runs/20261001/shared.txt": "shared evidence",
                "runtime/runs/20261002/prepared.json": {"source_paths": ["runtime/batches/used/batch.json"]},
                "runtime/runs/20261002/publication-manifest.json": {"files": [{"path": "runtime/runs/20261001/shared.txt"}]},
                "runtime/runs/20261002/selected.json": {"evidence": {"paper": {
                    "company_source": {"path": "papers/paper/first-page.txt"}}}},
                "runtime/runs/20261003/prepared.json": {"source_paths": ["runtime/batches/pending/batch.json"]},
                "runtime/runs/20261003/draft.txt": "unfinished",
            }
            for batch in ("used", "pending", "expired", "unseen", "future"):
                data[f"runtime/batches/{batch}/batch.json"] = {
                    "announcement_at": "2026-10-03T04:00:00+00:00" if batch == "future" else "2026-10-01T04:00:00+00:00",
                    "papers": [{"versioned_id": "2610.00002v1" if batch == "unseen" else "2610.00001v1",
                                "announce_type": "new"}]}
                data[f"runtime/batches/{batch}/rss.xml"] = "captured RSS"
            for name, value in data.items():
                if isinstance(value, dict):
                    d.atomic_write_json(root / name, value)
                else:
                    d.atomic_write_text(root / name, value)
            remote = {name: p.describe(root, root / name) for name in data}
            # An exact tree is sufficient even without the retained run's private extracts.
            (root / "runtime/runs/20261002/selected.json").unlink()
            deletes = retention_deletions(root, state, remote)
            self.assertEqual({"runtime/runs/20261001/old.txt", "runtime/batches/expired/batch.json",
                              "runtime/batches/expired/rss.xml"}, {x["path"] for x in deletes})
            # Cleanup must not use locally changed metadata to justify a deletion.
            d.atomic_write_json(root / "runtime/runs/20261003/prepared.json", {"source_paths": []})
            with self.assertRaisesRegex(ValueError, "differs from exact remote"):
                retention_deletions(root, state, remote)

    def test_rejects_non_runtime_and_escaping_paths_and_keeps_modified_local_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("README.md", "runtime/state.json", "runtime/runs/20261001/../../../README.md"):
                with self.assertRaises(ValueError):
                    deletion_path(root, name)
            path = root / "runtime/runs/20261001/old.txt"
            d.atomic_write_text(path, "old")
            item = p.describe(root, path)
            d.atomic_write_text(path, "local unsaved work")
            result = sync_deleted_files(root, [item])
            self.assertEqual([item["path"]], result["local_modified_kept"])
            self.assertEqual("local unsaved work", path.read_text())


class RetentionPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "work"
        self.root.mkdir()
        self.remote = self.base / "remote.git"
        git(self.base, "init", "--bare", str(self.remote))
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "core.autocrlf", "false")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "remote", "add", "origin", str(self.remote))
        self.run, _, _, _ = fixture_run(self.root)
        (self.run / "publication-manifest.json").unlink()
        (self.run / "receipt.json").unlink()
        state = d.new_state()
        state["completed_runs"]["20260928"] = {"status": "success"}
        d.atomic_write_json(self.root / "runtime/state.json", state)
        d.atomic_write_json(self.run / "state-before.json", state)
        prepared = p.read_json(self.run / "prepared.json")
        prepared["state_sha256"] = d.json_hash(state)
        d.atomic_write_json(self.run / "prepared.json", prepared)
        self.old = self.root / "runtime/runs/20260928/old.txt"
        d.atomic_write_text(self.old, "old completed snapshot")
        d.atomic_write_text(self.root / "README.md", "# Archive\n\n## 论文解读\n")
        git(self.root, "add", "README.md", "runtime/state.json", "runtime/runs/20260928/old.txt")
        git(self.root, "commit", "-m", "previous completed run")
        git(self.root, "push", "origin", "main")
        self.repo = p.GitRepository(self.root, "origin", "main")

    def plan(self):
        base = self.repo.fetch()
        return p.make_plan(self.root, "complete", base, self.repo.tree(base),
                           remote_state=self.repo.state(base),
                           remote_readme=self.repo.git("show", f"{base}:README.md"),
                           prepared=self.run / "prepared.json")

    def test_publish_deletes_old_snapshot_in_same_commit_and_retries_without_redelivery(self):
        old_papers = self.old.parent / "papers/2609.00001v1"
        cache = old_papers / "screening.txt"
        d.atomic_write_text(cache, "private extraction")
        note = old_papers / "notes.md"
        d.atomic_write_text(note, "keep my notes")
        unfinished = self.root / "runtime/runs/20260927/papers/2609.00001v1/first-page.txt"
        d.atomic_write_text(unfinished, "needed for a pending checkpoint")
        d.atomic_write_json(unfinished.parents[2] / "prepared.json", {"candidates": []})
        plan = self.plan()
        self.assertEqual([self.old.relative_to(self.root).as_posix()], [x["path"] for x in plan["deletions"]])
        # A tree with all writes but a missed deletion must not advance local state.
        bad_tree = {"commit_sha": "b" * 40, "tree": [
            *[{**x, "type": "blob"} for x in plan["files"]],
            {**plan["deletions"][0], "type": "blob"}]}
        with self.assertRaisesRegex(ValueError, "cleanup not reflected"):
            p.verify_plan(self.root, plan, bad_tree, "b" * 40)
        self.assertNotIn(self.run.name, d.read_state(self.root / "runtime/state.json")["completed_runs"])
        self.assertTrue(self.old.is_file())
        self.assertTrue(cache.exists())
        commit = self.repo.send(plan)
        result = p.verify_plan(self.root, plan, self.repo.confirm(commit), commit)
        self.assertTrue(result["new_delivery"])
        self.assertEqual(1, result["removed_files"])
        self.assertFalse(self.old.exists())
        self.assertFalse(cache.exists())
        self.assertTrue(note.exists())
        self.assertTrue(unfinished.exists())
        self.assertTrue((self.run / "papers/2609.00001v1/first-page.txt").exists())
        self.assertIn(self.run.name, json.loads(self.repo.state(commit))["completed_runs"])
        retried = p.publish(self.repo, self.run / "prepared.json")
        self.assertEqual(commit, retried["commit"])
        self.assertTrue(retried["already_complete"])
        self.assertFalse(retried["new_delivery"])

    def test_failed_push_does_not_remove_previous_runtime_or_advance_state(self):
        cache = self.old.parent / "papers/2609.12345v1/screening.txt"
        d.atomic_write_text(cache, "still needed")
        plan = self.plan()
        d.atomic_write_text(self.root / "new-note.txt", "concurrent work")
        git(self.root, "add", "new-note.txt")
        git(self.root, "commit", "-m", "concurrent update")
        git(self.root, "push", "origin", "main")
        with self.assertRaises(subprocess.CalledProcessError):
            self.repo.send(plan)
        self.assertTrue(self.old.is_file())
        self.assertTrue(cache.is_file())
        state = json.loads(self.repo.state(self.repo.fetch()))
        self.assertNotIn(self.run.name, state["completed_runs"])


class ConnectorDeletionTests(unittest.TestCase):
    def test_connector_sends_null_sha_for_deletion_and_preserves_expected_head(self):
        helper = Path(d.__file__).parent.parent / "references/connector-publish.js"
        script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const plan = {base_commit:'base',base_tree:'tree-base',phase:'complete',message:'complete',files:[],
  deletions:[{path:'runtime/runs/20261001/old.txt',sha:'old',size:3}]};
let treeArgs, refArgs, verified = false;
const ok = structuredContent => ({structuredContent});
global.tools = {
  exec_command: async ({cmd}) => {
    if (cmd.includes('print(len(')) return {exit_code:0,output:String(JSON.stringify(plan).length)};
    if (cmd.includes('start=int(sys.argv[2])')) return {exit_code:0,output:JSON.stringify(JSON.stringify(plan))};
    if (cmd.includes("'verify'")) {verified=true; return {exit_code:0,output:'{"state_saved":true}'};}
    return {exit_code:0,output:''};
  },
  mcp__codex_apps__github_fetch: async ({url}) => ok({content:JSON.stringify(
    url.includes('git/ref/') ? {object:{sha:'base'}} :
    url.includes('git/commits/') ? {sha:'new',tree:{sha:'tree-new'}} : {tree:[],sha:'tree-new'})}),
  mcp__codex_apps__github_create_blob: async () => {throw Error('A deletion must not upload a blob');},
  mcp__codex_apps__github_create_tree: async args => {treeArgs=args;return ok({sha:'tree-new'});},
  mcp__codex_apps__github_create_commit: async () => ok({sha:'new'}),
  mcp__codex_apps__github_update_ref: async args => {refArgs=args;return ok({});}
};
(async () => {
  await publishConnectorPlan({repository:'fixture/repo',branch:'main',workspace:'/tmp/fixture',
    planPath:'/tmp/plan.json',python:'python',publicationScript:'/tmp/publication.py'});
  assert.strictEqual(treeArgs.tree_elements[0].sha,null);
  assert.strictEqual(refArgs.expected_sha,'base');
  assert.strictEqual(refArgs.force,false);
  assert(verified);
  process.stdout.write('OK');
})().catch(error => {console.error(error);process.exit(1)});
'''
        result = subprocess.run(["node", "-e", script, str(helper)], text=True, capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("OK", result.stdout)
