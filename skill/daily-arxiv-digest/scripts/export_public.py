"""Produce a reader-only directory from one committed private snapshot. No push."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from state_store import EMAIL, release_identity


SKILL = "skill/daily-arxiv-digest"
ROOT_FILES = {"README.md", "LICENSE", ".gitignore", ".gitattributes", ".github/workflows/tests.yml"}


def reader_digest(text: str) -> str:
    lines = []
    paper_id = None
    for line in text.splitlines():
        if line.startswith(("- 筛选记录：", "> - 📝 **摘要**")):
            continue
        if line.startswith("> - 🔗 **论文链接**"):
            match = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5}v\d+)", line)
            if not match:
                raise ValueError("Paper card lacks a versioned link")
            paper_id = match[1]
        image = re.fullmatch(r"!\[(.*)\]\(assets/([^)]+)\)", line)
        if image:
            # Early weekly editions only identify the paper in its figure filename.
            version = re.search(r"\d{4}\.\d{4,5}v\d+", image[2])
            key = version[0] if version else paper_id
            if not key:
                raise ValueError("Figure lacks a versioned paper link")
            line = f"[查看原文图示 · {image[1]}](https://arxiv.org/pdf/{key})"
        lines.append(line)
    result = "\n".join(lines) + "\n"
    if re.search(r"!\[|<img\b|assets/|SCREENING\.md|\*\*摘要\*\*", result, re.I):
        raise ValueError("Unrecognized private digest content")
    return result


def export_public(root: Path, destination: Path) -> None:
    root, destination = root.resolve(), destination.resolve()
    if destination.exists() or destination.is_relative_to(root):
        raise ValueError("Use a new directory outside the private repository")

    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(root), *args])

    commit = git("rev-parse", "HEAD").decode().strip()
    state = json.loads(git("show", f"{commit}:runtime/state.json"))
    digests = {}
    for version, row in state["digested_versions"].items():
        digests.setdefault(row["digest"], set()).add(version)
    if not all(re.fullmatch(r"digests/\d{4}-\d{2}-\d{2}/README\.md", p) for p in digests):
        raise ValueError("Unexpected digest path")
    release = json.loads(git("show", f"{commit}:{SKILL}/release.json"))
    paths = ROOT_FILES | set(digests) | {f"{SKILL}/{p}" for p in release["files"]}
    paths.update(f"{SKILL}/{p}" for p in ("release.json", "assets/icon.svg", "agents/openai.yaml"))
    archive = git("archive", commit, "--", *sorted(paths), f"{SKILL}/tests/test_*.py")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        out = Path(tmp) / "export"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
            for entry in tree:
                if entry.isdir():
                    continue
                name = entry.name
                test = re.fullmatch(f"{SKILL}/tests/test_[^/]+[.]py", name)
                if not entry.isfile() or (name not in paths and not test):
                    raise ValueError(f"Unexpected archive entry: {name}")
                data = tree.extractfile(entry).read()
                if name in digests:
                    data = reader_digest(data.decode()).encode()
                    ids = set(re.findall(r"https://arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}v\d+)", data.decode()))
                    if ids != digests[name]:
                        raise ValueError(f"Reader links differ from delivered versions: {name}")
                if name == ".gitignore":
                    data += b"\n/runtime/\n"
                if any(not (test and email.endswith(b"@example.invalid")) for email in EMAIL.findall(data)):
                    raise ValueError(f"Review email address in {name}")
                target = out / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        release_identity(out / SKILL)
        out.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    export_public(Path.cwd(), parser.parse_args().destination)
