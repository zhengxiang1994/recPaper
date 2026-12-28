"""Shared values and local file utilities."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


UTC = timezone.utc


SHANGHAI = timezone(timedelta(hours=8), name="Asia/Shanghai")


CATEGORY = "cs.IR"


API_ENDPOINTS = ("https://export.arxiv.org/api/query", "https://arxiv.org/api/query")


RSS_URL = "https://rss.arxiv.org/rss/cs.IR"


USER_AGENT = "daily-arxiv-digest/3.0 (personal research digest)"


ARXIV_ID_PATTERN = r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?"


SUCCESS_STATUSES = {"verified", "visual_review_passed"}


def extract_arxiv_id(value: str) -> str:
    match = re.search(ARXIV_ID_PATTERN, value or "", re.I)
    return match.group(0) if match else ""


def base_arxiv_id(value: str) -> str:
    return re.sub(r"v\d+$", "", extract_arxiv_id(value), flags=re.I)


def markdown_headings(markdown: str) -> list[tuple[int, int, str]]:
    """ATX headings outside code/math fences as (line index, level, text)."""
    headings, fence = [], ""
    for number, line in enumerate(markdown.split("\n")):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if (marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence)
                    and not line.strip().lstrip(fence[0])):
                fence = ""
            continue
        if marker:
            fence = marker.group(1)
            continue
        heading = re.match(r"^(#{1,6})[ \t]+(.*?)[ \t#]*$", line)
        if heading:
            headings.append((number, len(heading.group(1)), heading.group(2).strip()))
    return headings


def normalize_text(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").lower()))


def title_similarity(left: str, right: str) -> float:
    a, b = normalize_text(left), normalize_text(right)
    if not a or not b:
        return 0.0
    # PDF line wrapping may split a title word: RECOMMEN-\nDATION.
    # Accept an exact normalized title after joining only line-end hyphens;
    # retain the original comparison for genuine hyphenated compounds.
    joined = [normalize_text(re.sub(r"(?<=[A-Za-z])[-\u00ad][ \t]*\r?\n[ \t]*(?=[A-Za-z])", "", x))
              for x in (left, right)]
    if joined[0] and joined[1] and (joined[0] in joined[1] or joined[1] in joined[0]):
        return 1.0
    if a in b or b in a:
        return 1.0
    sequence = SequenceMatcher(None, a, b).ratio()
    aw, bw = set(a.split()), set(b.split())
    return max(sequence, len(aw & bw) / max(1, len(aw | bw)))


def source_coverage(expected: str, actual: str) -> float:
    expected_words = set(normalize_text(expected).split())
    actual_words = set(normalize_text(actual).split())
    return len(expected_words & actual_words) / max(1, len(expected_words))


def parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=parsed.tzinfo or UTC).astimezone(UTC)
    except (ValueError, AttributeError):
        return None


def atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON {path}: {exc}") from exc


@dataclass
class Paths:
    workspace: Path
    run_date: str

    @property
    def base(self) -> Path:
        return self.workspace / "runtime"

    @property
    def state(self) -> Path:
        return self.base / "state.json"

    @property
    def run_dir(self) -> Path:
        return self.base / "runs" / self.run_date

    @property
    def prepared(self) -> Path:
        return self.run_dir / "prepared.json"

    @property
    def digest(self) -> Path:
        return self.workspace / "digests" / f"{self.run_date[:4]}-{self.run_date[4:6]}-{self.run_date[6:8]}" / "README.md"
