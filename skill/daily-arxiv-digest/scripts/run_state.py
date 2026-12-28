"""Pure state transitions for completed screening; no files, rendering or Git."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from common import CATEGORY, parse_time
from state_store import json_hash, validate_state

# Downloads that keep failing (e.g. an exact-version PDF returning 404) stop
# being retried daily and wait for an explicit enqueue instead.
MAX_AUTOMATIC_ATTEMPTS = 4


def project_pending(state: dict, prepared: dict, decisions: dict, *, completed_at: str | None = None) -> dict:
    """Resolve the full queue once by the same rules for rendering and commit."""
    pending = deepcopy(state["pending_versions"])
    for paper in prepared.get("candidates", []):
        key = paper["versioned_id"]
        if decisions[key]["status"] != "pending":
            pending.pop(key, None)
            continue
        decision = deepcopy(decisions[key])
        previous = pending.get(key) or state["screened_versions"].get(key, {})
        retry = decision.get("retry", "automatic")
        if retry not in ("automatic", "manual"):
            raise ValueError(f"{key}: pending retry must be automatic or manual")
        automatic_attempts = None
        if retry == "automatic":
            # An explicit enqueue restarts the budget; otherwise count consecutive failures.
            woken = key in prepared.get("intake", {})
            automatic_attempts = 1 if woken else previous.get(
                "automatic_attempts", previous.get("attempts", 0)) + 1
            if automatic_attempts >= MAX_AUTOMATIC_ATTEMPTS:
                retry = "manual"
                decision["retry_escalated"] = (
                    f"automatic retry stopped after {automatic_attempts} attempts; enqueue to retry")
        decision["retry"] = retry
        pending[key] = {
            "paper": deepcopy(paper), "decision": decision, "retry": retry,
            "last_attempt_at": completed_at, "attempts": previous.get("attempts", 0) + 1,
        }
        if automatic_attempts is not None:
            pending[key]["automatic_attempts"] = automatic_attempts
    return pending


def count_manual(pending: dict) -> int:
    return sum(item.get("retry", item.get("decision", {}).get("retry", "automatic")) == "manual"
               for item in pending.values())


def complete_run(state: dict[str, Any], prepared: dict[str, Any], decisions: dict[str, Any],
                 *, run_id: str, digest_path: str | None, manifest_hash: str,
                 completed_at: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute state for the publisher's atomic commit without mutating inputs."""
    validate_state(state)
    if prepared.get("replay"):
        raise ValueError("Replay is preview-only and cannot complete a durable run")
    existing = state["completed_runs"].get(run_id)
    if existing:
        if existing.get("publication_manifest_sha256") != manifest_hash:
            raise ValueError("This run was already committed with different inputs")
        return deepcopy(state), deepcopy(existing)
    if prepared.get("state_sha256") != json_hash(state):
        raise ValueError("Persistent state changed since prepare; reconcile before committing this run")
    candidates = prepared.get("candidates", [])
    if set(decisions) != {paper["versioned_id"] for paper in candidates}:
        raise ValueError("decisions must cover every candidate exactly once")
    if any(item.get("status") not in {"selected", "excluded", "pending"} for item in decisions.values()):
        raise ValueError("Invalid screening status")
    selected = [paper for paper in candidates if decisions[paper["versioned_id"]]["status"] == "selected"]
    if bool(selected) != bool(digest_path):
        raise ValueError("Selected papers require a completed digest; an empty run cannot publish a digest")
    window = prepared.get("window", {})
    start, end = parse_time(window.get("start", "")), parse_time(window.get("end", ""))
    if not start or not end or start > end:
        raise ValueError("Run has no valid discovery window")
    if not parse_time(completed_at):
        raise ValueError("Run has no valid completion time")

    result = deepcopy(state)
    result["pending_versions"] = project_pending(state, prepared, decisions, completed_at=completed_at)
    retry_counts = {"automatic": 0, "manual": 0}
    for paper in candidates:
        key = paper["versioned_id"]
        decision = decisions[key]
        previous = state["pending_versions"].get(key) or state["screened_versions"].get(key, {})
        if decision["status"] == "pending":
            result["screened_versions"].pop(key, None)
            retry_counts[result["pending_versions"][key]["retry"]] += 1
        else:
            result["screened_versions"][key] = {
                "title": paper["title"], "screened_at": completed_at,
                "decision": deepcopy(decision), "run_id": run_id,
            }
        requested_at = prepared.get("intake", {}).get(key, {}).get("requested_at") or previous.get("intake_requested_at")
        if requested_at:
            completed = result["pending_versions"] if decision["status"] == "pending" else result["screened_versions"]
            completed[key]["intake_requested_at"] = requested_at
    for paper in selected:
        result["digested_versions"][paper["versioned_id"]] = {
            "title": paper["title"], "completed_at": completed_at, "digest": digest_path,
            "run_id": run_id, "publication_manifest_sha256": manifest_hash,
        }

    coverage = deepcopy(prepared.get("coverage", {}))
    if coverage.get("status") != "covered":
        gap = {"start": window["start"], "end": window["end"],
               "reason": coverage.get("note", "announcement coverage not certified"), "run_id": run_id}
        gap["id"] = json_hash({key: gap[key] for key in ("start", "end")})[:16]
        if not any(item["id"] == gap["id"] for item in result["coverage_gaps"]):
            result["coverage_gaps"].append(gap)
    old = parse_time(result.get("last_discovery_at", ""))
    result["last_discovery_at"] = max(end, old or end).isoformat()
    if coverage.get("status") == "covered" and not result["coverage_gaps"]:
        result["last_covered_at"] = result["last_discovery_at"]
    rss_batch = parse_time(coverage.get("rss_batch", ""))
    if rss_batch and coverage.get("rss_batch_complete"):
        previous = parse_time(result.get("last_rss_batch", ""))
        result["last_rss_batch"] = max(rss_batch, previous or rss_batch).isoformat()
    coverage_status = coverage.get("status", "limited")
    pending_total = len(result["pending_versions"])
    manual_pending = count_manual(result["pending_versions"])
    run = {
        "run_id": run_id,
        "status": "success" if not pending_total and coverage_status == "covered" else "partial",
        "delivery_status": "published" if selected else "not_needed",
        "screening_status": "pending" if pending_total else "complete",
        "coverage_status": coverage_status, "coverage": coverage,
        "historical_coverage_status": "limited" if result["coverage_gaps"] else "covered",
        "open_coverage_gaps": deepcopy(result["coverage_gaps"]),
        "finished_at": completed_at, "category": CATEGORY, "skill": deepcopy(prepared.get("skill", {})),
        "counts": {status: sum(item["status"] == status for item in decisions.values())
                   for status in ("selected", "excluded", "pending")},
        "pending_retries": retry_counts, "pending_total": pending_total, "manual_pending": manual_pending,
        "selected_versions": [paper["versioned_id"] for paper in selected],
        "digest_path": digest_path, "publication_manifest_sha256": manifest_hash,
    }
    result["completed_runs"][run_id] = deepcopy(run)
    result["updated_at"] = completed_at
    return result, run
