"""Official source capture and durable candidate preparation."""
from __future__ import annotations

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
from pathlib import Path
import re
import time
from typing import Any
import xml.etree.ElementTree as ET
from state_store import SCHEMA, json_hash, new_state, read_state, release_identity, repository_path, validate_state
from common import API_ENDPOINTS, ARXIV_ID_PATTERN, CATEGORY, Paths, RSS_URL, SHANGHAI, USER_AGENT, UTC, atomic_write_bytes, atomic_write_json, base_arxiv_id, extract_arxiv_id, load_json, parse_time


def request_bytes(
    url: str, *, params: dict[str, Any] | None = None, attempts: int = 3
) -> tuple[bytes, str, str]:
    import requests

    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = requests.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                timeout=(15, 90),
                allow_redirects=True,
            )
            if response.status_code in {429, 503} and attempt + 1 < attempts:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = float(retry_after)
                except ValueError:
                    try:
                        delay = (parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds()
                    except (TypeError, ValueError):
                        delay = 3 * 2 ** attempt
                time.sleep(min(max(delay, 3), 30))
                continue
            response.raise_for_status()
            return response.content, response.url, response.headers.get("content-type", "")
        except requests.RequestException as exc:
            last_error = exc
            # Missing/forbidden resources do not become available on retry.
            if isinstance(exc, requests.HTTPError) and exc.response is not None:
                if exc.response.status_code not in {408, 429, 500, 502, 503, 504}:
                    break
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"request failed: {url}: {last_error}")


def parse_atom(payload: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(payload)
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        raise ValueError("API response is not an Atom feed")
    papers: list[dict[str, Any]] = []
    for entry in root.findall("a:entry", ns):
        abs_url = (entry.findtext("a:id", default="", namespaces=ns) or "").strip()
        versioned_id = extract_arxiv_id(abs_url)
        if not re.fullmatch(r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})v\d+", versioned_id):
            raise ValueError("API entry must provide an exact version ID")
        links = {
            node.get("type", ""): node.get("href", "")
            for node in entry.findall("a:link", ns)
        }
        primary = entry.find("x:primary_category", ns)
        categories = [node.get("term", "") for node in entry.findall("a:category", ns)]
        papers.append(
            {
                "arxiv_id": base_arxiv_id(versioned_id),
                "versioned_id": versioned_id,
                "title": " ".join((entry.findtext("a:title", default="", namespaces=ns) or "").split()),
                "abstract": " ".join((entry.findtext("a:summary", default="", namespaces=ns) or "").split()),
                "authors": [
                    " ".join((node.findtext("a:name", default="", namespaces=ns) or "").split())
                    for node in entry.findall("a:author", ns)
                ],
                "published": entry.findtext("a:published", default="", namespaces=ns),
                "updated": entry.findtext("a:updated", default="", namespaces=ns),
                "primary_category": primary.get("term", "") if primary is not None else "",
                "categories": categories,
                "abs_url": f"https://arxiv.org/abs/{versioned_id}",
                "pdf_url": links.get("application/pdf") or f"https://arxiv.org/pdf/{versioned_id}",
                "html_url": f"https://arxiv.org/html/{versioned_id}",
            }
        )
    return papers


def parse_rss(payload: bytes) -> tuple[list[dict[str, Any]], datetime, set[str]]:
    root = ET.fromstring(payload)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS feed has no channel")
    skipped = {
        (node.text or "").strip().lower()
        for node in channel.findall("./skipDays/day")
        if (node.text or "").strip()
    }
    namespace = {
        "arxiv": "http://arxiv.org/schemas/atom",
        "dc": "http://purl.org/dc/elements/1.1/",
    }
    papers = []
    for item in channel.findall("item"):
        description = item.findtext("description", default="")
        match = re.match(
            rf"\s*arXiv:({ARXIV_ID_PATTERN})\s+Announce Type:\s*([^\s]+)\s+Abstract:\s*(.*)",
            description,
            flags=re.I | re.S,
        )
        if not match:
            raise ValueError("RSS item has an unsupported description")
        versioned_id, announce_type, abstract = match.groups()
        if not re.fullmatch(r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})v\d+", versioned_id):
            raise ValueError("RSS entry must provide an exact version ID")
        published = parsedate_to_datetime(
            item.findtext("pubDate", default="")
        ).astimezone(UTC)
        categories = [
            (node.text or "").strip()
            for node in item.findall("category")
            if (node.text or "").strip()
        ]
        creator = item.findtext("dc:creator", default="", namespaces=namespace)
        papers.append(
            {
                "arxiv_id": base_arxiv_id(versioned_id),
                "versioned_id": versioned_id,
                "title": " ".join(item.findtext("title", default="").split()),
                "abstract": " ".join(abstract.split()),
                "authors": [name.strip() for name in creator.split(",") if name.strip()],
                "published": published.isoformat(),
                "updated": published.isoformat(),
                "primary_category": "",
                "categories": categories,
                "announce_type": announce_type.lower(),
                "abs_url": f"https://arxiv.org/abs/{versioned_id}",
                "pdf_url": f"https://arxiv.org/pdf/{versioned_id}",
                "html_url": f"https://arxiv.org/html/{versioned_id}",
            }
        )
    # lastBuildDate is cache generation time, not announcement identity.
    batch_text = channel.findtext("pubDate", default="").strip()
    try:
        batch = parsedate_to_datetime(batch_text).astimezone(UTC) if batch_text else (
            parse_time(papers[0]["published"]) if papers else None
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("RSS has no valid announcement date") from exc
    if batch is None or any(parse_time(p["published"]).date() != batch.date() for p in papers):
        raise ValueError("RSS must describe one dated announcement batch")
    return papers, batch, skipped


def determine_window(
    state: dict[str, Any], now: datetime, initial_hours: int, overlap_hours: int
) -> tuple[datetime, datetime]:
    end = now.astimezone(UTC)
    previous = parse_time(state.get("last_discovery_at", ""))
    start = previous - timedelta(hours=overlap_hours) if previous else end - timedelta(hours=initial_hours)
    return start, end


def capture(workspace: Path, *, now: datetime | None = None) -> Path:
    """Persist an official announcement before any state or review operation."""
    payload, source, _ = request_bytes(RSS_URL, attempts=2)
    papers, announcement, skipped = parse_rss(payload)
    directory = workspace / "runtime" / "batches" / announcement.date().isoformat()
    path = directory / "batch.json"
    identity = {"announcement_at": announcement.isoformat(),
                "skipped_days": sorted(skipped), "papers": papers}
    if path.exists():
        existing = load_json(path, None)
        if all(existing[key] == value for key, value in identity.items()):
            return path
        # Keep both observations immutable. Ignore cache-only XML changes.
        directory = directory.with_name(directory.name + "-" + json_hash(identity))
        path = directory / "batch.json"
        if path.exists():
            saved = load_json(path, None)
            if any(saved[key] != value for key, value in identity.items()):
                raise ValueError("Snapshot identity mismatch")
            return path
    atomic_write_bytes(directory / "rss.xml", payload)
    atomic_write_json(path, {**identity, "source": source,
                            "rss_sha256": hashlib.sha256(payload).hexdigest(),
                            "captured_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat()})
    return path


def backfill(workspace: Path, start: datetime, end: datetime, *,
             page_size: int = 100, max_pages: int = 20, primary_only: bool = False) -> Path:
    """Save a successful API submission-window query independently of daily RSS."""
    if start > end:
        raise ValueError("Backfill start must be before end")
    window = {"start": start.astimezone(UTC).isoformat(), "end": end.astimezone(UTC).isoformat()}
    directory = workspace / "runtime" / "backfills" / json_hash({**window, "primary_only": primary_only})[:16]
    path = directory / "history.json"
    if path.exists():
        return path
    papers: dict[str, dict[str, Any]] = {}
    sources, snapshots = [], []
    for page in range(max_pages):
        params = {"search_query": f"cat:{CATEGORY}", "start": page * page_size,
                  "max_results": page_size, "sortBy": "submittedDate", "sortOrder": "descending"}
        failures = []
        for endpoint in API_ENDPOINTS:
            try:
                payload, source, _ = request_bytes(endpoint, params=params)
                entries = parse_atom(payload)
                break
            except (RuntimeError, ValueError, ET.ParseError) as exc:
                failures.append(str(exc))
        else:
            raise RuntimeError("arXiv API endpoints failed: " + " | ".join(failures))
        snapshot = directory / f"api-{page:03d}.xml"
        atomic_write_bytes(snapshot, payload)
        snapshots.append(repository_path(snapshot, workspace))
        sources.append(source)
        oldest = None
        for paper in entries:
            published = parse_time(paper["published"])
            if published:
                oldest = published if oldest is None else min(oldest, published)
            if published and start <= published <= end and CATEGORY in paper["categories"]:
                if not primary_only or paper["primary_category"] == CATEGORY:
                    papers[paper["versioned_id"]] = paper
        if not entries or len(entries) < page_size or oldest and oldest < start:
            atomic_write_json(path, {"window": window, "primary_only": primary_only,
                                    "sources": sources, "source_paths": snapshots,
                                    "papers": sorted(papers.values(), key=lambda item: item["published"], reverse=True)})
            return path
        if page + 1 < max_pages:
            time.sleep(3)
    raise RuntimeError("API page limit reached before the start of the backfill window")


def announcement_coverage(batches: list[dict[str, Any]], state: dict[str, Any],
                          start: datetime, end: datetime) -> dict[str, Any]:
    """RSS certifies announcement dates; API submission windows cannot fill them."""
    if not batches:
        return {"basis": "announcement_batch", "status": "limited", "note": "No captured RSS batch."}
    batches = sorted(batches, key=lambda item: item["announcement_at"])
    skipped = set.intersection(*(set(item["skipped_days"]) for item in batches))
    # A dated channel without items is a feed that has not been populated yet,
    # not an announcement with zero papers: it certifies nothing, like repair-coverage.
    populated = [item for item in batches if item["papers"]]
    dates = {parse_time(item["announcement_at"]).date() for item in populated}
    empty = sorted({parse_time(item["announcement_at"]).date().isoformat() for item in batches
                    if not item["papers"]} - {day.isoformat() for day in dates})
    previous = parse_time(state.get("last_rss_batch", ""))
    day = previous.date() + timedelta(days=1) if previous else start.date()
    missing = []
    while day <= end.date():
        if day not in dates and day.strftime("%A").lower() not in skipped:
            missing.append(day.isoformat())
        day += timedelta(days=1)
    coverage = {"basis": "announcement_batch", "status": "limited" if missing else "covered"}
    if populated:
        latest = parse_time(populated[-1]["announcement_at"])
        coverage.update(rss_batch=latest.isoformat(), rss_batch_complete=True,
                        announcement_date=latest.date().isoformat())
    if missing:
        notes = []
        empty_missing = [day for day in missing if day in empty]
        absent = [day for day in missing if day not in empty]
        if absent:
            notes.append("Missing official announcement snapshots: " + ", ".join(absent))
        if empty_missing:
            notes.append("Official RSS snapshot had no items (feed not yet populated): "
                         + ", ".join(empty_missing))
        coverage.update(missing_announcement_dates=missing, note="; ".join(notes))
        if empty_missing:
            coverage["empty_announcement_dates"] = empty_missing
    return coverage


def enqueue(workspace: Path, paper_path: Path, reason: str, *, now: datetime | None = None) -> Path:
    paper = load_json(paper_path, None)
    required = ("versioned_id", "title", "abstract", "authors", "categories", "abs_url", "pdf_url", "html_url")
    if not isinstance(paper, dict) or any(not paper.get(key) for key in required):
        raise ValueError("Enqueue requires complete paper metadata including original abstract and source URLs")
    if not re.fullmatch(r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})v\d+", paper["versioned_id"]) or not reason.strip():
        raise ValueError("Enqueue requires an exact version ID and a reason")
    path = workspace / "runtime" / "inbox" / f"{paper['versioned_id'].replace('/', '_')}.json"
    atomic_write_json(path, {"paper": paper, "reason": reason,
                            "requested_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat()})
    return path


def prepare(workspace: Path, *, initial_hours: int = 72, overlap_hours: int = 6,
            now: datetime | None = None, retry_empty: bool = False) -> Path:
    """Build one review run from durable sources, without network or rendering tools."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    paths = Paths(workspace, now.astimezone(SHANGHAI).strftime("%Y%m%d"))
    state = read_state(paths.state)
    if not retry_empty and paths.prepared.exists():
        raise ValueError("run already exists; reuse its prepared.json or use an isolated workspace")
    unfinished = unfinished_runs(workspace, state)
    if unfinished:
        raise ValueError("Resume unfinished run before prepare: " + ", ".join(unfinished))
    retry_of, previous_batch = None, None
    prior_inputs, prior_ids = set(), set()
    if retry_empty:
        day = paths.run_date
        today = {key: value for key, value in state["completed_runs"].items()
                 if re.fullmatch(day + r"(?:-r\d+)?", key)}
        if not today:
            raise ValueError("Retry needs a completed empty run from today")
        sequence = lambda key: int(key.split("-r", 1)[1]) if "-r" in key else 0
        retry_of = max(today, key=sequence)
        prior = today[retry_of]
        if paths.digest.exists() or any(run.get("digest_path") for run in today.values()):
            raise ValueError("A same-day digest already exists; retry cannot overwrite it")
        previous_batch = parse_time(prior.get("coverage", {}).get("rss_batch", ""))
        for run_id in today:
            parent = load_json(paths.base / "runs" / run_id / "prepared.json", None)
            if parent is None:
                raise ValueError("Restore same-day prepared inputs before retry")
            prior_inputs.update(parent.get("source_paths", []))
            prior_ids.update(p["versioned_id"] for p in parent["candidates"])
        known = set(today) | {p.name for p in (paths.base / "runs").glob(day + "-r*")
                             if p.is_dir() and re.fullmatch(day + r"-r\d+", p.name)}
        paths = Paths(workspace, f"{day}-r{max(map(sequence, known)) + 1:02d}")
    if paths.prepared.exists():
        raise ValueError("run already exists; reuse its prepared.json or use an isolated workspace")
    skill = release_identity(Path(__file__).resolve().parent.parent)
    start, end = determine_window(state, now, initial_hours, overlap_hours)
    screened, pending = state["screened_versions"], state["pending_versions"]
    delivered = state["digested_versions"]
    seen_bases = {base_arxiv_id(key) for bucket in (screened, pending, delivered) for key in bucket}
    replacement_types = {"replace", "replace-cross"}
    held = {key for key, item in pending.items()
            if item.get("retry", item.get("decision", {}).get("retry", "automatic")) == "manual"}
    fetched, batches, sources, source_paths = {}, [], [], []
    fresh_rss_ids = set()
    previous = parse_time(state.get("last_rss_batch", ""))
    coverage_start = previous.date() + timedelta(days=1) if previous else start.date()
    saved = [(path, load_json(path, None)) for path in sorted((paths.base / "batches").glob("*/batch.json"))]
    saved = [(path, batch) for path, batch in saved if parse_time(batch["announcement_at"]) <= end]
    for index, (path, batch) in enumerate(saved):
        new_papers = [paper for paper in batch["papers"]
                      if (paper["announce_type"] in {"new", "cross"}
                          or (paper["announce_type"] in replacement_types
                              and base_arxiv_id(paper["versioned_id"]) not in seen_bases))
                      and paper["versioned_id"] not in screened and paper["versioned_id"] not in delivered
                      and paper["versioned_id"] not in held]
        for_coverage = parse_time(batch["announcement_at"]).date() >= coverage_start or index == len(saved) - 1
        if not new_papers and not for_coverage:
            continue
        raw = path.with_name("rss.xml")
        if hashlib.sha256(raw.read_bytes()).hexdigest() != batch["rss_sha256"]:
            raise ValueError(f"Captured RSS differs from batch metadata: {raw}")
        if for_coverage:
            batches.append(batch)
        if (retry_empty and repository_path(path, workspace) not in prior_inputs
                and (previous_batch is None or parse_time(batch["announcement_at"]) >= previous_batch)):
            fresh_rss_ids.update(paper["versioned_id"] for paper in new_papers)
        sources.append(batch["source"])
        source_paths += [repository_path(path, workspace), repository_path(raw, workspace)]
        fetched.update({paper["versioned_id"]: paper for paper in new_papers})
    for path in sorted((paths.base / "backfills").glob("*/history.json")):
        history = load_json(path, None)
        new_papers = [paper for paper in history["papers"] if parse_time(paper["published"]) <= end
                      and paper["versioned_id"] not in screened and paper["versioned_id"] not in delivered
                      and paper["versioned_id"] not in held]
        if not new_papers:
            continue
        fetched.update({paper["versioned_id"]: paper for paper in new_papers})
        sources += history["sources"]
        source_paths += [repository_path(path, workspace), *history["source_paths"]]
    merged = {key: item["paper"] for key, item in pending.items() if key not in held}
    merged.update(fetched)
    intake = {}
    for path in sorted((paths.base / "inbox").glob("*.json")):
        item = load_json(path, None)
        paper = item["paper"]; key = paper["versioned_id"]
        requested = parse_time(item["requested_at"])
        consumed_request = (screened.get(key) or pending.get(key) or {}).get("intake_requested_at")
        if key in delivered or requested > now or consumed_request == item["requested_at"]:
            continue
        merged[key] = paper
        intake[key] = {"reason": item["reason"], "requested_at": item["requested_at"]}
    # Prefer explicit/pending/normal candidates; recover one latest unseen revision.
    normal_bases = {base_arxiv_id(key) for key, paper in merged.items()
                    if key in pending or key in intake
                    or paper.get("announce_type") not in replacement_types}
    recoveries = {}
    for key, paper in list(merged.items()):
        if key in pending or key in intake or paper.get("announce_type") not in replacement_types:
            continue
        del merged[key]
        base = base_arxiv_id(key)
        previous = recoveries.get(base)
        if base not in normal_bases and (previous is None
                or int(key.rsplit("v", 1)[1]) > int(previous["versioned_id"].rsplit("v", 1)[1])):
            recoveries[base] = paper
    merged.update({paper["versioned_id"]: paper for paper in recoveries.values()})
    if retry_empty:
        merged = {key: paper for key, paper in merged.items()
                  if key in fresh_rss_ids and key not in prior_ids and key not in pending}
    candidates = list(merged.values())
    if retry_empty and not fresh_rss_ids.intersection(merged):
        raise ValueError("Retry needs unprocessed candidates from a newer official RSS batch")
    payload = {
        "schema_version": SCHEMA, "status": "prepared", "category": CATEGORY,
        "primary_only": False, "generated_at": now.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "sources": list(dict.fromkeys(sources)), "source_paths": sorted(set(source_paths)),
        "coverage": announcement_coverage(batches, state, start, end),
        "open_coverage_gaps": state["coverage_gaps"], "state_sha256": json_hash(state),
        "skill": {"version": skill["version"], "fingerprint": skill["fingerprint"]},
        "counts": {"captured_candidates": len(fetched), "new_candidates": len(candidates)},
        "intake": intake, "candidates": candidates,
        "deferred_pending": sorted(held - set(merged)),
    }
    if retry_of:
        payload["retry_of"] = retry_of
    atomic_write_json(paths.run_dir / "state-before.json", state)
    atomic_write_json(paths.prepared, payload)
    return paths.prepared


def replay_snapshot(workspace: Path, snapshot: Path, run_date: str) -> Path:
    datetime.strptime(run_date, "%Y%m%d")
    prepared = load_json(snapshot, None)
    if not isinstance(prepared, dict) or not isinstance(prepared.get("candidates"), list):
        raise ValueError("Replay needs an actual saved prepared.json, not a hand-built historical date")
    for paper in prepared["candidates"]:
        if not re.fullmatch(r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})v\d+", paper.get("versioned_id", "")) or not paper.get("abstract"):
            raise ValueError("Snapshot must preserve exact version IDs and original abstracts")
    paths = Paths(workspace, run_date)
    if paths.prepared.exists():
        raise ValueError("Replay run already exists; choose an isolated workspace")
    state = read_state(paths.state)
    skill = release_identity(Path(__file__).resolve().parent.parent)
    prepared.update(replay=True, schema_version=SCHEMA, state_sha256=json_hash(state),
                    snapshot_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                    skill={"version": skill["version"], "fingerprint": skill["fingerprint"]})
    atomic_write_json(paths.run_dir / "state-before.json", state)
    atomic_write_json(paths.prepared, prepared)
    return paths.prepared


def unfinished_runs(workspace: Path, state: dict[str, Any]) -> list[str]:
    runs = workspace / "runtime" / "runs"
    return sorted({path.parent.name for pattern in ("*/prepared.json", "*/publication-manifest.json")
                   for path in runs.glob(pattern) if path.parent.name not in state["completed_runs"]
                   and not load_json(path.parent / "prepared.json", {}).get("replay")})


def run_status(workspace: Path, state: dict, *, now: datetime | None = None) -> dict:
    """Read-only checks after capture. Never start a run or certify a gap."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    previous = now.astimezone(SHANGHAI).date() - timedelta(days=1)
    while previous.weekday() >= 5:
        previous -= timedelta(days=1)
    day = previous.strftime("%Y%m%d")
    completed = state["completed_runs"]
    missing = bool(completed) and not any(key[:8] == day for key in completed)
    batches, missing_files = [], []
    for path in sorted((workspace / "runtime/batches").glob("*/batch.json")):
        if not path.with_name("rss.xml").is_file():
            missing_files.append(path.parent.name)
        else:
            batches.append(load_json(path, None))
    warning = announcement_coverage(batches, state, now, now).get("note")
    if missing_files:
        warning = "Missing rss.xml: " + ", ".join(missing_files)
    return {"unfinished_runs": unfinished_runs(workspace, state),
            "previous_workday_missing": day if missing else None,
            "source_warning": warning}


def init_state(workspace: Path, published_index: Path | None, new_history: bool) -> Path:
    path = Paths(workspace, "").state
    if path.exists():
        raise ValueError("State already exists; never initialize over it")
    if not published_index and not new_history:
        raise ValueError("Explicitly choose --published-index or --new-history")
    state = new_state()
    if published_index:
        index = load_json(published_index, None)
        if not isinstance(index, dict) or not isinstance(index.get("papers"), dict):
            raise ValueError("Published index needs a papers object with exact version IDs")
        for key, item in index["papers"].items():
            if not re.fullmatch(r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})v\d+", key) or not item.get("digest"):
                raise ValueError("Invalid published index entry")
            state["digested_versions"][key] = item
        state["migration"] = {"mode": "published_only", "source_sha256": json_hash(index),
                              "screening_history": "unknown", "coverage_history": "unknown"}
        if index.get("last_discovery_at"):
            if not parse_time(index["last_discovery_at"]):
                raise ValueError("Invalid discovery checkpoint")
            state["last_discovery_at"] = index["last_discovery_at"]
        state["coverage_gaps"] = index.get("coverage_gaps", [])
    else:
        state["migration"] = {"mode": "new_history", "coverage_history": "unknown"}
    atomic_write_json(path, validate_state(state))
    return path


def repair_coverage(workspace: Path, gap_id: str, snapshots: list[Path]) -> Path:
    state_path = Paths(workspace, "").state
    state = read_state(state_path)
    gap = next((g for g in state["coverage_gaps"] if g["id"] == gap_id), None)
    if not gap:
        raise ValueError("Unknown coverage gap")
    batches, papers, evidence = {}, {}, []
    skipped = None
    for source in snapshots:
        raw = source.read_bytes()
        items, build, skip = parse_rss(raw)
        if not items:
            raise ValueError("An empty RSS snapshot does not certify a batch")
        skipped = skip if skipped is None else skipped & skip
        date = build.date()
        ids = {x["versioned_id"] for x in items}
        if date in batches and batches[date] != ids:
            raise ValueError("Conflicting snapshots for one batch date")
        batches[date] = ids
        papers.update({x["versioned_id"]: x for x in items if x["announce_type"] in {"new", "cross"}})
        evidence.append({"batch": build.isoformat(), "sha256": hashlib.sha256(raw).hexdigest()})
    day = parse_time(gap["start"]).date(); end = parse_time(gap["end"]).date()
    while day <= end:
        if day.strftime("%A").lower() not in (skipped or set()) and day not in batches:
            raise ValueError(f"No complete official announcement snapshot for {day}")
        day += timedelta(days=1)
    for key, paper in papers.items():
        if key not in state["screened_versions"] and key not in state["digested_versions"]:
            state["pending_versions"].setdefault(key, {"paper": paper,
                "decision": {"status": "pending", "stage": "abstract", "reason": "Recovered from announcement gap"}})
    directory = workspace / "runtime" / "coverage-repairs" / gap_id
    for i, source in enumerate(snapshots):
        atomic_write_bytes(directory / f"rss-{i:03d}.xml", source.read_bytes())
    atomic_write_json(directory / "evidence.json", {"gap": gap, "snapshots": evidence, "recovered": sorted(papers)})
    state["coverage_gaps"] = [g for g in state["coverage_gaps"] if g["id"] != gap_id]
    state.setdefault("coverage_repairs", {})[gap_id] = {"evidence": repository_path(directory / "evidence.json", workspace),
                                                        "snapshot_hashes": evidence}
    atomic_write_json(state_path, state)
    return state_path
