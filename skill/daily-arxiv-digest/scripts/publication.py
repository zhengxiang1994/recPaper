"""Publish a digest with Git, or produce the same transaction for a GitHub connector.

One final commit contains the reviewed inputs, optional digest and new state.
Plans contain explicit file bytes; neither transport stages the working tree.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from common import UTC, atomic_write_bytes, atomic_write_json, atomic_write_text
from edition import publication_manifest
from review import read_screening
from retention import clean_paper_caches, deletion_path, retention_deletions, sync_deleted_files
from run_state import complete_run
from state_store import blob_sha, json_hash, publication_input, repository_path, validate_state, verify_publication


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def describe(root: Path, path: Path) -> dict:
    return describe_bytes(repository_path(path, root), path.read_bytes())


def describe_bytes(path: str, data: bytes) -> dict:
    return {"path": path, "size": len(data),
            "sha": blob_sha(data), "content": base64.b64encode(data).decode("ascii")}


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def entries(tree: dict, commit: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or tree.get("commit_sha") != commit:
        raise ValueError("Use a tree read from the exact base commit")
    if tree.get("truncated") or not isinstance(tree.get("tree"), list):
        raise ValueError("A complete recursive remote tree is required")
    return {item["path"]: item for item in tree["tree"] if item.get("type") == "blob"}


def run_paths(root: Path, prepared: Path) -> tuple[Path, Path, Path]:
    prepared = prepared.resolve()
    relative = repository_path(prepared, root)
    if not re.fullmatch(r"runtime/runs/\d{8}(?:-r\d+)?/prepared\.json", relative):
        raise ValueError("Expected runtime/runs/YYYYMMDD[-rNN]/prepared.json")
    date = prepared.parent.name
    report = root / "digests" / f"{date[:4]}-{date[4:6]}-{date[6:8]}" / "README.md"
    return prepared.parent, prepared.parent / "selected.json", report


def checkpoint_paths(root: Path, prepared: Path | None, batch: Path | None,
                     inbox: Path | None, paths: list[Path]) -> list[Path]:
    files = list(paths)
    if batch:
        folder = batch if batch.is_dir() else batch.parent
        files += [folder / "batch.json", folder / "rss.xml"]
    if inbox:
        files.append(inbox)
    if prepared:
        run, _, _ = run_paths(root, prepared)
        if (run / "publication-manifest.json").exists():
            raise ValueError("This run has a publication manifest; resume publish")
        files += [prepared, run / "state-before.json"]
        files += [root / value for value in read_json(prepared).get("source_paths", [])]
        files += [p for p in (run / "reviews").glob("*") if p.is_file()]
        files += [run / name for name in ("shortlist.json", "selected.json") if (run / name).is_file()]
    for path in files:
        name = repository_path(path, root)
        if not name.startswith(("runtime/batches/", "runtime/backfills/", "runtime/inbox/", "runtime/runs/")):
            raise ValueError(f"Not a capture or run checkpoint path: {name}")
        if path.name in {"run.json", "receipt.json", "publication-manifest.json"}:
            raise ValueError(f"Completed publication files use publish, not checkpoint: {name}")
    if not files:
        raise ValueError("Checkpoint needs --batch, --prepared, --inbox or --paths")
    return sorted(set(path.resolve() for path in files))


def update_index(root: Path, prepared: Path, selected: Path, text: str) -> Path:
    """Index delivered content only, preserving existing entries and other prose."""
    path = root / "README.md"
    marker = next((heading for heading in ("## 论文解读", "## 日报与周报") if heading in text), None)
    if marker is None:
        raise ValueError("README needs the 论文解读 index section")
    prefix, section = text.split(marker, 1)
    following = re.search(r"\n## ", section)
    old, suffix = (section[:following.start()], section[following.start():]) if following else (section, "")
    records = {}
    section_lines = old.splitlines(keepends=True)
    index_lines = []
    for number, line in enumerate(section_lines):
        match = re.search(r"\]\(digests/(\d{4}-\d{2}-\d{2})/README\.md\)", line)
        if match:
            index_lines.append(number)
            if not re.search(r"日报（0 篇）", line):
                records[match.group(1)] = re.sub(
                    r"\s*·\s*\[[^\]]+\]\(digests/\d{4}-\d{2}-\d{2}/SCREENING\.md\)",
                    "", line.rstrip("\r\n"))
    run_id = prepared.parent.name
    count = len(read_json(selected)["paper_ids"])
    date = f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}"
    directory = root / "digests" / date
    if not count:
        records.pop(date, None)
    elif (directory / "README.md").is_file():
        heading = (directory / "README.md").read_text(encoding="utf-8").partition("\n")[0]
        heading_prefix = f"# 搜广推论文速递｜{date}｜"
        topic = heading[len(heading_prefix):].strip() if heading.startswith(heading_prefix) else "日报"
        label = topic.replace("\\", "\\\\").replace("[", r"\[").replace("]", r"\]")
        line = f"- [{date}｜{label}（{count} 篇）](digests/{date}/README.md)"
        records[date] = line
    body = "\n".join(records[key] for key in sorted(records, reverse=True))
    if index_lines:
        replacement = []
        for number, line in enumerate(section_lines):
            if number == index_lines[0]:
                replacement.append(body + "\n")
            elif number not in index_lines:
                replacement.append(line)
        section = "".join(replacement)
    else:
        section = old.rstrip("\r\n") + "\n\n" + body + "\n"
    atomic_write_text(path, prefix + "## 论文解读" + section + suffix)
    return path


def check_state(prepared: Path, remote_tree: dict, remote_state: bytes) -> dict:
    """Read authoritative state from the same commit used to build the plan."""
    remote_entries = {x["path"]: x for x in remote_tree["tree"]}
    remote_entry = remote_entries.get("runtime/state.json", {})
    if remote_entry.get("sha") != blob_sha(remote_state) or remote_entry.get("size") != len(remote_state):
        raise ValueError("Remote state must be read from the same exact commit as its tree")
    state = validate_state(json.loads(remote_state))
    saved = remote_entries.get(f"runtime/runs/{prepared.parent.name}/prepared.json")
    if saved and saved["sha"] != blob_sha(prepared.read_bytes()):
        raise ValueError("Prepared input is immutable after checkpoint; resume its original snapshot")
    if prepared.parent.name not in state["completed_runs"] and json_hash(state) != read_json(prepared)["state_sha256"]:
        raise ValueError("Persistent state changed since prepare; reconcile before publication")
    return state


def make_plan(root: Path, phase: str, commit: str, tree: dict, *,
              remote_state: bytes | None = None, remote_readme: bytes | None = None,
              prepared: Path | None = None,
              batch: Path | None = None, inbox: Path | None = None,
              paths: list[Path] | None = None) -> dict:
    root = root.resolve()
    remote = entries(tree, commit)
    already_complete = False
    deletions = []
    if phase == "checkpoint":
        files = checkpoint_paths(root, prepared, batch, inbox, paths or [])
        if prepared:
            if remote_state is None:
                raise ValueError("A prepared checkpoint requires exact remote state")
            state = check_state(prepared, tree, remote_state)
            if prepared.parent.name in state["completed_runs"]:
                raise ValueError("This run is complete; use publish to verify its existing commit")
        descriptions = [describe_bytes(*publication_input(root, path)) for path in files]
        for item in descriptions:
            if (item["path"].startswith("runtime/batches/") and item["path"] in remote
                    and item["sha"] != remote[item["path"]]["sha"]):
                raise ValueError("Cannot overwrite an immutable RSS snapshot")
    elif phase == "complete":
        if prepared is None or remote_state is None:
            raise ValueError("Publishing requires --prepared and exact remote state")
        run, selected, report = run_paths(root, prepared)
        saved = read_json(prepared)
        if saved.get("replay"):
            raise ValueError("A replay is preview-only")
        manifest_path = run / "publication-manifest.json"
        state = check_state(prepared, tree, remote_state)
        completed = state["completed_runs"].get(run.name)
        if completed:
            already_complete = True
            manifest = read_json(manifest_path)
            if completed.get("publication_manifest_sha256") != json_hash(manifest):
                raise ValueError("This run was already committed with different inputs")
            # A complete remote run already has all content and state. No PDF,
            # materialization or new commit is needed after a lost response.
            verify_publication(root, manifest, tree, commit)
            files = [root / item["path"] for item in manifest["files"]] + [manifest_path, run / "run.json"]
            descriptions = [describe(root, path) for path in sorted(set(files))]
            descriptions.append(describe_bytes("runtime/state.json", remote_state))
            for item in descriptions:
                expected = remote.get(item["path"], {})
                if expected.get("sha") != item["sha"] or expected.get("size") != item["size"]:
                    raise ValueError(f"Completed run differs from remote: {item['path']}")
        else:
            if "-r" in run.name:
                prior = state["completed_runs"].get(saved.get("retry_of"), {})
                if saved.get("retry_of", "")[:8] != run.name[:8] or not prior:
                    raise ValueError("Retry must retain its completed same-day parent run")
                if (repository_path(report, root) in remote
                        or any(key[:8] == run.name[:8] and value.get("digest_path")
                               for key, value in state["completed_runs"].items())):
                    raise ValueError("A same-day digest already exists; retry cannot overwrite it")
            has_digest = bool(read_json(selected)["paper_ids"])
            if has_digest:
                if remote_readme is None:
                    raise ValueError("Digest publication requires README bytes from the exact base commit")
                expected = remote.get("README.md", {})
                if expected.get("sha") != blob_sha(remote_readme) or expected.get("size") != len(remote_readme):
                    raise ValueError("Remote README must be read from the same exact commit as its tree")
                update_index(root, prepared, selected, remote_readme.decode("utf-8"))
            manifest_path = publication_manifest(root, prepared, selected, report if has_digest else None)
            manifest = read_json(manifest_path)
            manifest_hash = json_hash(manifest)
            # Reuse the completion time when a send failed before its reply.
            draft = read_json(run / "run.json") if (run / "run.json").is_file() else {}
            completed_at = (draft["finished_at"] if draft.get("publication_manifest_sha256") == manifest_hash
                            else datetime.now(UTC).isoformat())
            next_state, record = complete_run(state, saved, read_screening(saved, selected),
                run_id=run.name, digest_path=manifest["digest_path"], manifest_hash=manifest_hash,
                completed_at=completed_at)
            atomic_write_json(run / "run.json", record)
            files = [root / item["path"] for item in manifest["files"]] + [manifest_path, run / "run.json"]
            if has_digest:
                files.append(root / "README.md")
            descriptions = [describe(root, path) for path in sorted(set(files))]
            # The staged state is part of this transaction, not local history.
            descriptions.append(describe_bytes("runtime/state.json", json_bytes(next_state)))
            deletions = retention_deletions(root, next_state, remote,
                                            (item["path"] for item in descriptions))
    else:
        raise ValueError("Publication phase must be checkpoint or complete")
    return {"schema_version": 1, "phase": phase, "base_commit": commit,
            "base_tree": tree["sha"], "prepared": repository_path(prepared, root) if prepared else None,
            "already_complete": already_complete,
            "deletions": deletions,
            "message": f"digest: {phase} {prepared.parent.name if prepared else 'capture'}",
            "files": sorted(descriptions, key=lambda item: item["path"])}


def verify_plan(root: Path, plan: dict, tree: dict, commit: str) -> dict:
    """Read back the single transaction, then synchronize local state."""
    remote = entries(tree, commit)
    planned = {}
    for item in plan["files"]:
        data = base64.b64decode(item["content"], validate=True)
        if repository_path(root / item["path"], root) != item["path"]:
            raise ValueError("Unsafe publication path")
        if len(data) != item["size"] or blob_sha(data) != item["sha"]:
            raise ValueError(f"Plan bytes differ: {item['path']}")
        expected = remote.get(item["path"], {})
        if expected.get("sha") != item["sha"] or expected.get("size") != item["size"]:
            raise ValueError(f"Remote bytes differ or missing: {item['path']}")
        planned[item["path"]] = data
    for item in plan.get("deletions", []):
        deletion_path(root, item["path"])
        if item["path"] in planned or item["path"] in remote:
            raise ValueError(f"Runtime cleanup not reflected in remote tree: {item['path']}")
    result = {"phase": plan["phase"], "commit": commit, "verified_files": len(planned),
              "state_saved": plan["phase"] == "complete",
              "already_complete": plan.get("already_complete", False)}
    result["removed_files"] = len(plan.get("deletions", []))
    if plan["phase"] == "complete":
        state = validate_state(json.loads(planned["runtime/state.json"]))
        run_id = Path(plan["prepared"]).parent.name
        record = state["completed_runs"][run_id]
        atomic_write_bytes(root / "runtime/state.json", planned["runtime/state.json"])
        result.update({key: record[key] for key in ("coverage_status", "screening_status", "pending_total",
                                                     "manual_pending", "pending_retries") if key in record})
        result.update(digest_path=record["digest_path"], counts=record["counts"],
                      delivery_status="published" if record["digest_path"] else "not_needed",
                      new_delivery=bool(record["digest_path"]) and not result["already_complete"])
    result.update(sync_deleted_files(root, plan.get("deletions", [])))
    if plan["phase"] == "complete":
        result["local_cache_removed"] = clean_paper_caches(root, state, remote, result["local_modified_kept"])
    return result


class GitRepository:
    """Concrete native transport; uses a private index and ordinary FF pushes."""
    def __init__(self, root: Path, remote: str, branch: str):
        self.root, self.remote, self.branch = root, remote, branch

    def git(self, *args: str, data: bytes | None = None, env: dict | None = None) -> bytes:
        return subprocess.run(["git", "-C", str(self.root), *args], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True, env=env).stdout

    def fetch(self) -> str:
        self.git("fetch", "--no-tags", self.remote, f"refs/heads/{self.branch}")
        return self.git("rev-parse", "FETCH_HEAD").decode().strip()

    def tree(self, commit: str) -> dict:
        rows = []
        for line in self.git("ls-tree", "-rlz", commit).split(b"\0"):
            if not line:
                continue
            info, path = line.split(b"\t", 1)
            mode, kind, sha, size = info.split()
            rows.append({"path": path.decode(), "mode": mode.decode(), "type": kind.decode(),
                         "sha": sha.decode(), "size": int(size)})
        return {"commit_sha": commit, "sha": self.git("rev-parse", f"{commit}^{{tree}}").decode().strip(),
                "truncated": False, "tree": rows}

    def state(self, commit: str) -> bytes:
        return self.git("show", f"{commit}:runtime/state.json")

    def send(self, plan: dict) -> str:
        with tempfile.TemporaryDirectory(prefix="digest-index-") as directory:
            environment = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
            self.git("read-tree", plan["base_commit"], env=environment)
            records = []
            written = {item["path"] for item in plan["files"]}
            for item in plan.get("deletions", []):
                deletion_path(self.root, item["path"])
                if item["path"] in written:
                    raise ValueError("A publication cannot write and delete the same path")
                records.append(f"0 {'0' * 40}\t{item['path']}\0".encode())
            for item in plan["files"]:
                data = base64.b64decode(item["content"])
                sha = self.git("hash-object", "-w", "--stdin", data=data).decode().strip()
                if sha != item["sha"]:
                    raise ValueError(f"Plan bytes changed: {item['path']}")
                records.append(f"100644 blob {sha}\t{item['path']}\0".encode())
            self.git("update-index", "-z", "--index-info", data=b"".join(records), env=environment)
            tree = self.git("write-tree", env=environment).decode().strip()
        if tree == plan["base_tree"]:
            return plan["base_commit"]
        commit = self.git("commit-tree", tree, "-p", plan["base_commit"], "-m", plan["message"]).decode().strip()
        self.git("push", self.remote, f"{commit}:refs/heads/{self.branch}")
        return commit

    def confirm(self, commit: str) -> dict:
        current = self.fetch()
        self.git("merge-base", "--is-ancestor", commit, current)
        return self.tree(commit)


def transact(repo: GitRepository, phase: str, *, prepared: Path | None = None,
             batch: Path | None = None, inbox: Path | None = None,
             paths: list[Path] | None = None) -> dict:
    base = repo.fetch()
    plan = make_plan(repo.root, phase, base, repo.tree(base),
                     remote_state=repo.state(base) if prepared else None,
                     remote_readme=repo.git("show", f"{base}:README.md") if phase == "complete" else None,
                     prepared=prepared, batch=batch, inbox=inbox, paths=paths)
    commit = repo.send(plan)
    return verify_plan(repo.root, plan, repo.confirm(commit), commit)


def publish(repo: GitRepository, prepared: Path) -> dict:
    return transact(repo, "complete", prepared=prepared)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("checkpoint", "publish", "plan"):
        command = commands.add_parser(name)
        command.add_argument("--prepared", type=Path, required=name == "publish")
        if name != "publish":
            command.add_argument("--batch", type=Path)
            command.add_argument("--inbox", type=Path)
            command.add_argument("--paths", type=Path, nargs="*", default=[])
        if name == "plan":
            command.add_argument("--phase", choices=("checkpoint", "complete"), required=True)
            command.add_argument("--base-commit", required=True)
            command.add_argument("--remote-tree", type=Path, required=True)
            command.add_argument("--remote-state", type=Path)
            command.add_argument("--remote-readme", type=Path)
            command.add_argument("--output", type=Path, required=True)
        else:
            command.add_argument("--remote", default="origin")
            command.add_argument("--branch", default="main")
    verify = commands.add_parser("verify")
    verify.add_argument("--plan", type=Path, required=True)
    verify.add_argument("--remote-tree", type=Path, required=True)
    verify.add_argument("--commit", required=True)
    args = parser.parse_args()
    root = args.workspace.resolve()
    if args.command == "verify":
        result = verify_plan(root, read_json(args.plan), read_json(args.remote_tree), args.commit)
    else:
        prepared = args.prepared.resolve() if args.prepared else None
        if args.command == "plan":
            plan = make_plan(root, args.phase, args.base_commit, read_json(args.remote_tree),
                             remote_state=args.remote_state.read_bytes() if args.remote_state else None,
                             remote_readme=args.remote_readme.read_bytes() if args.remote_readme else None,
                             prepared=prepared, batch=args.batch, inbox=args.inbox, paths=args.paths)
            atomic_write_json(args.output, plan)
            result = {"plan": str(args.output), "phase": plan["phase"], "files": len(plan["files"])}
        else:
            repo = GitRepository(root, args.remote, args.branch)
            result = publish(repo, prepared) if args.command == "publish" else transact(
                repo, "checkpoint", prepared=prepared, batch=args.batch, inbox=args.inbox, paths=args.paths)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

