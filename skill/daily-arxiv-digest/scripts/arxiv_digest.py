"""Command-line entry points for the arXiv digest workflow."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
import shutil
import os
from typing import Any
sys.path.insert(0, str(Path(__file__).resolve().parent))
from state_store import (
    VERSION, json_hash, new_state, read_state,
    release_identity, verify_publication,
)
from common import (
    API_ENDPOINTS, CATEGORY, Paths, RSS_URL,
    atomic_write_json, atomic_write_text, load_json, parse_time,
    title_similarity,
)
from sources import (
    announcement_coverage, backfill, capture, enqueue,
    init_state, parse_rss, prepare, repair_coverage,
    replay_snapshot, request_bytes, run_status, unfinished_runs,
)
from review import (
    approve_visual_review, ensure_pdf, extract_figure, extract_pdf_text,
    lint_markdown_math, materialize, pdf_source, pdf_to_markdown,
    read_screening, read_selected, render_pages, resolve_selected,
    reusable_materialization, screen_candidates, screening_audit, source_hashes,
    sources_unchanged, validate_figures, validate_math_syntax, validate_paper_metadata,
    validate_review_structure,
)
from edition import (
    assemble, finish, publication_manifest, render_overview_row,
    render_paper_card, restore_review_evidence,
)
from run_state import (
    complete_run,
)

def check_environment(stage: str = "all") -> dict[str, Any]:
    import importlib.util

    requirements = {"capture": ["requests"],
                    "review": ["requests", "bs4", "markdownify", "pymupdf", "PIL"],
                    "publish": ["PIL"]}
    modules = sorted({name for key, names in requirements.items()
                      if stage in {key, "all"} for name in names})
    missing = [name for name in modules if importlib.util.find_spec(name) is None]
    math_errors = validate_math_syntax([]) if stage in {"publish", "all"} else []
    return {"ok": not missing and not math_errors, "stage": stage, "missing_modules": missing,
            "math_errors": math_errors, "pdf_text_backend": "poppler" if shutil.which("pdftotext") else "pymupdf_text",
            "python": sys.executable, "node": shutil.which("node"),
            "node_modules": os.environ.get("DIGEST_NODE_MODULES") or os.environ.get("CODEX_PRIMARY_RUNTIME_NODE_MODULES"),
            "category": CATEGORY, "version": VERSION}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare, review and publish a resumable arXiv cs.IR digest")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("--stage", choices=("capture", "review", "publish", "all"), default="all")
    release = sub.add_parser("release")
    release.add_argument("--write", action="store_true", help="Maintainers only: record hashes after all edits")
    release.add_argument("--expect-version")
    release.add_argument("--expect-fingerprint")
    initial = sub.add_parser("init-state")
    group = initial.add_mutually_exclusive_group(required=True)
    group.add_argument("--published-index", type=Path)
    group.add_argument("--new-history", action="store_true")
    sub.add_parser("status")
    sub.add_parser("capture")
    backfill_parser = sub.add_parser("backfill")
    backfill_parser.add_argument("--start", type=parse_time, required=True)
    backfill_parser.add_argument("--end", type=parse_time, required=True)
    backfill_parser.add_argument("--page-size", type=int, default=100)
    backfill_parser.add_argument("--max-pages", type=int, default=20)
    backfill_parser.add_argument("--primary-only", action="store_true")
    intake = sub.add_parser("enqueue")
    intake.add_argument("--paper", type=Path, required=True)
    intake.add_argument("--reason", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--initial-hours", type=int, default=72)
    prepare_parser.add_argument("--overlap-hours", type=int, default=6)
    prepare_parser.add_argument("--retry-new", "--retry-empty", dest="retry_empty", action="store_true",
                                help="Screen only new candidates in a fresh same-day RSS snapshot")
    audit = sub.add_parser("screening-audit")
    audit.add_argument("--prepared", type=Path, required=True)
    audit.add_argument("--selected", type=Path, required=True)
    replay = sub.add_parser("replay")
    replay.add_argument("--snapshot", type=Path, required=True)
    replay.add_argument("--run-date", required=True)
    repair = sub.add_parser("repair-coverage")
    repair.add_argument("--gap-id", required=True)
    repair.add_argument("--snapshots", type=Path, nargs="+", required=True)
    for name in ("screen", "materialize"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--prepared", type=Path, required=True)
        cmd.add_argument("--shortlist", type=Path, required=True)
    restore = sub.add_parser("restore-review-evidence")
    restore.add_argument("--prepared", type=Path, required=True)
    restore.add_argument("--selected", type=Path, required=True)
    render_parser = sub.add_parser("render-pages")
    render_parser.add_argument("--manifest", type=Path, required=True)
    render_parser.add_argument("--pages", required=True)
    figure_parser = sub.add_parser("extract-figure")
    figure_parser.add_argument("--manifest", type=Path, required=True)
    figure_parser.add_argument("--page", type=int, required=True)
    figure_parser.add_argument("--clip", required=True)
    figure_parser.add_argument("--output", type=Path, required=True)
    figure_parser.add_argument("--caption", required=True)
    approve_parser = sub.add_parser("approve-visual-review")
    approve_parser.add_argument("--manifest", type=Path, required=True)
    approve_parser.add_argument("--checked-pages", required=True)
    approve_parser.add_argument("--note", required=True)
    assemble_parser = sub.add_parser("assemble")
    assemble_parser.add_argument("--prepared", type=Path, required=True)
    assemble_parser.add_argument("--selected", type=Path, required=True)
    assemble_parser.add_argument("--output", type=Path)
    for name in ("publication-manifest", "finish"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--prepared", type=Path, required=True)
        cmd.add_argument("--digest", type=Path)
        cmd.add_argument("--selected", type=Path, required=True)
        if name == "finish":
            cmd.add_argument("--preview", action="store_true", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    workspace = args.workspace.resolve()
    skill_root = Path(__file__).resolve().parent.parent
    if args.command == "check":
        result = check_environment(args.stage)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2
    if args.command == "release":
        value = release_identity(skill_root, verify=not args.write)
        if args.write:
            atomic_write_json(skill_root / "release.json", value)
        if args.expect_version and value["version"] != args.expect_version or args.expect_fingerprint and value["fingerprint"] != args.expect_fingerprint:
            raise ValueError("Loaded skill does not match required release")
        print(json.dumps({k: v for k, v in value.items() if k != "files"}))
        return 0
    if args.command == "init-state":
        result = init_state(workspace, args.published_index, args.new_history)
    elif args.command == "status":
        state = read_state(Paths(workspace, "").state)
        print(json.dumps({"schema_version": state["schema_version"],
            "last_discovery_at": state.get("last_discovery_at"), "last_rss_batch": state.get("last_rss_batch"),
            "last_covered_at": state.get("last_covered_at"), "open_gaps": len(state["coverage_gaps"]),
            "pending": len(state["pending_versions"]), "digested": len(state["digested_versions"]),
            **run_status(workspace, state),
            "migration": state.get("migration")}, ensure_ascii=False))
        return 0
    elif args.command == "capture":
        result = capture(workspace)
    elif args.command == "backfill":
        if args.start is None or args.end is None:
            raise ValueError("Backfill requires ISO timestamps for start and end")
        result = backfill(workspace, args.start, args.end, page_size=args.page_size,
                          max_pages=args.max_pages, primary_only=args.primary_only)
    elif args.command == "enqueue":
        result = enqueue(workspace, args.paper.resolve(), args.reason)
    elif args.command == "prepare":
        result = prepare(workspace, initial_hours=args.initial_hours, overlap_hours=args.overlap_hours,
                         retry_empty=args.retry_empty)
    elif args.command == "screening-audit":
        print(json.dumps(screening_audit(args.prepared.resolve(), args.selected.resolve()), ensure_ascii=False, indent=2))
        return 0
    elif args.command == "replay":
        result = replay_snapshot(workspace, args.snapshot.resolve(), args.run_date)
    elif args.command == "repair-coverage":
        result = repair_coverage(workspace, args.gap_id, args.snapshots)
    elif args.command == "screen":
        result = screen_candidates(args.prepared.resolve(), args.shortlist.resolve())
    elif args.command == "materialize":
        result = materialize(args.prepared.resolve(), skill_root, args.shortlist.resolve())
    elif args.command == "restore-review-evidence":
        result = restore_review_evidence(workspace, args.prepared.resolve(), args.selected.resolve())
    elif args.command == "render-pages":
        print("\n".join(str(path) for path in render_pages(args.manifest.resolve(), args.pages)))
        return 0
    elif args.command == "extract-figure":
        result = extract_figure(args.manifest.resolve(), args.page, args.clip, args.output, args.caption)
    elif args.command == "approve-visual-review":
        result = approve_visual_review(args.manifest.resolve(), args.checked_pages, args.note)
    elif args.command == "assemble":
        result = assemble(args.prepared.resolve(), args.output.resolve() if args.output else None, args.selected.resolve())
    elif args.command == "publication-manifest":
        result = publication_manifest(workspace, args.prepared.resolve(), args.selected.resolve(),
                                      args.digest.resolve() if args.digest else None)
    else:
        result = finish(workspace, args.prepared.resolve(), args.digest.resolve() if args.digest else None,
                        args.selected.resolve(), preview=args.preview)
    print(result if result is not None else json.dumps({"digest": None, "delivery_status": "not_needed"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
