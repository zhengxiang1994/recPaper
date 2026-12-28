"""Deterministic reader artifacts from reviewed papers."""
from __future__ import annotations

import json
import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from run_state import count_manual, project_pending
from state_store import blob_sha, json_hash, make_publication_manifest, read_state, release_identity, repository_path
from common import SHANGHAI, Paths, UTC, atomic_write_json, markdown_headings, atomic_write_text, load_json
from review import lint_markdown_math, read_screening, read_selected, sources_unchanged, validate_figures, validate_paper_metadata, validate_review_depth, validate_review_structure


def render_paper_card(paper: dict[str, Any], metadata: dict[str, Any]) -> str:
    authors = "、".join(paper.get("authors", []))
    affiliations = "、".join(metadata["affiliations"])
    keywords = "、".join(metadata["keywords"])
    return "\n".join([
        f"## {metadata.get('short_title', paper['title']).strip()}",
        "",
        "### 📄 论文信息",
        "",
        f"> - 🔗 **论文链接**：[{paper['title']}]({paper['abs_url']})",
        f"> - 👥 **作者**：{authors}",
        f"> - 🏢 **组织**：{affiliations}",
        f"> - 🧭 **方向**：{metadata['direction']}",
        f"> - 🔑 **关键词**：{keywords}",
        "> - 📝 **摘要**：" + " ".join(metadata["abstract_translation"].strip().splitlines()),
    ])


REVIEW_TOP_LEVEL = 3  # digest H1 > paper H2 > review sections H3


def shift_headings(markdown: str, top: int = REVIEW_TOP_LEVEL) -> str:
    """Re-level ATX headings outside code/math fences so the shallowest one is `top`."""
    lines = markdown.split("\n")
    headings = [(number, level) for number, level, _ in markdown_headings(markdown)]
    if not headings:
        return markdown
    offset = top - min(level for _, level in headings)
    for number, level in headings:
        lines[number] = "#" * max(1, min(6, level + offset)) + lines[number][level:]
    return "\n".join(lines)


def render_review(paper: dict[str, Any], metadata: dict[str, Any], review: str) -> str:
    return f"{render_paper_card(paper, metadata)}\n\n{shift_headings(review.strip())}"


def format_window(window: dict[str, Any]) -> str:
    def local(value: str) -> str:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return moment.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")
        except (AttributeError, ValueError):
            return value or "未知"
    return f"{local(window.get('start', ''))} 至 {local(window.get('end', ''))}（北京时间）"


def escape_markdown_table_cell(value: Any) -> str:
    return "<br>".join(str(value).splitlines()).replace("|", r"\|")


def render_overview_row(paper: dict[str, Any], metadata: dict[str, Any]) -> str:
    title = escape_markdown_table_cell(paper["title"])
    guide = metadata["reading_guide"]
    cells = [str(guide["priority"])] + [escape_markdown_table_cell(guide[field])
             for field in ("problem", "increment", "production_change")]
    return f"| [{title}]({paper['abs_url']}) | " + " | ".join(cells) + " |"


def validated_inputs(prepared_path: Path, selected_path: Path, digest_dir: Path, *, allow_restored: bool = False):
    prepared = load_json(prepared_path, {})
    run = prepared_path.parent
    verified = None
    if allow_restored and (run / "publication-manifest.json").is_file():
        verified = committed_reviews(run.resolve().parents[2], prepared_path, selected_path)
    # A local flag by itself is not a receipt. Compare every restored review
    # against the exact reconstruction before relaxing any source-byte check.
    restored = verified is not None
    if restored:
        for key, evidence in verified.items():
            local = load_json(run / "papers" / key / "manifest.json", {})
            if local.get("restored_from_verified_run") is not True:
                restored = False
                break
            if local != evidence:
                raise ValueError(f"{key}: restored review differs from the committed evidence")
    selected = read_selected(prepared, selected_path, require_evidence=True, archived=restored)
    decisions = read_screening(prepared, selected_path, archived=restored)
    rows, reviews, order = [], [], []
    for paper in selected:
        key = paper["versioned_id"]
        manifest = verified[key] if restored else load_json(run / "papers" / key / "manifest.json", {})
        if manifest.get("status") != "visual_review_passed":
            raise ValueError(f"{key} requires visual review")
        if not restored and (
            not sources_unchanged(manifest) or
            manifest.get("visual_review", {}).get("source_hashes") != manifest.get("source_hashes")
        ):
            raise ValueError(f"{key}: source bytes changed since visual review; materialize and review again")
        review_path = prepared_path.parent / "reviews" / f"{key}.md"
        metadata = load_json(prepared_path.parent / "reviews" / f"{key}.json", None)
        review = review_path.read_text(encoding="utf-8") if review_path.is_file() else ""
        errors = (validate_paper_metadata(metadata) + validate_review_structure(review)
                  + validate_review_depth(review)
                  + lint_markdown_math(review) + validate_figures(review, manifest, digest_dir))
        if errors:
            raise ValueError(f"{key}: {'; '.join(errors)}")
        card = render_paper_card(paper, metadata)
        if errors := lint_markdown_math(card):
            raise ValueError(f"{key} information card: {'; '.join(errors)}")
        rows.append(render_overview_row(paper, metadata))
        reviews.append(render_review(paper, metadata, review))
        order.append(metadata["reading_guide"]["priority"])
    if errors := validate_edition(order):
        raise ValueError("; ".join(errors))
    ranked = priority_order(order)
    rows, reviews = [rows[i] for i in ranked], [reviews[i] for i in ranked]
    return prepared, selected, decisions, rows, reviews, restored


def validate_edition(priorities: list[int]) -> list[str]:
    """Priority 1 marks the few to read first: at most half an edition, at least one allowed."""
    cap = max(1, len(priorities) // 2)
    if (first := priorities.count(1)) > cap:
        return [f"{first} of {len(priorities)} papers have priority 1; at most {cap} — "
                "1 marks the few to read first, rate the rest 2 or 3"]
    return []


def priority_order(priorities: list[int]) -> list[int]:
    """Suggested-first papers lead the title, table and body; ties keep screening order."""
    return sorted(range(len(priorities)), key=lambda index: (priorities[index], index))


def assemble(prepared_path: Path, output: Path | None, selected_path: Path) -> Path | None:
    if output is None:
        output = Paths(prepared_path.parents[3], prepared_path.parent.name).digest
    prepared, selected, decisions, rows, reviews, _ = validated_inputs(
        prepared_path, selected_path, output.parent, allow_restored=True)
    screening = format_screening(prepared_path, selected_path, prepared, decisions)
    atomic_write_text(prepared_path.parent / "SCREENING.md", screening)
    if not selected:
        return None
    atomic_write_text(output, format_digest(prepared, prepared_path.parent.name, rows, reviews, decisions))
    atomic_write_text(output.parent / "SCREENING.md", screening)
    return output


def format_screening(prepared_path: Path, selected_path: Path, prepared: dict, decisions: dict) -> str:
    state = read_state(prepared_path.parent / "state-before.json")
    if json_hash(state) != prepared["state_sha256"]:
        raise ValueError("State snapshot differs from prepared input")
    pending = project_pending(state, prepared, decisions)
    manual = count_manual(pending)
    current = sum(item["status"] == "pending" for item in decisions.values())
    lines = [f"# {prepared_path.parent.name} 来源覆盖与筛选记录", "",
             f"- 来源覆盖：{prepared.get('coverage', {}).get('status', 'unknown')}",
             *([f"- 覆盖说明：{prepared['coverage']['note']}"] if prepared.get("coverage", {}).get("note") else []),
             f"- 历史未补齐缺口：{len(prepared.get('open_coverage_gaps', []))}",
             f"- 本轮待核实：{current} 篇",
             f"- 累计待核实：{len(pending)} 篇（自动重试 {len(pending) - manual} 篇，人工复核 {manual} 篇）",
             f"- Skill：{prepared.get('skill', {}).get('version', 'unknown')}", ""]
    evidence = load_json(selected_path, {}).get("evidence", {})
    for paper in prepared.get("candidates", []):
        key = paper["versioned_id"]; item = decisions[key]
        lines += [f"- `{key}`｜{item['status']}｜{item['reason']}"]
        if item["status"] == "pending":
            entry = pending[key]
            detail = ""
            if item.get("retry", "automatic") == "automatic" and entry["retry"] == "manual":
                detail = f"（连续 {entry['automatic_attempts']} 次未能核实，转人工复核）"
            lines += [f"  - 后续处理：{entry['retry']}{detail}"]
        if item.get("source"):
            lines += [f"  - 证据位置：{item['source']['locator']}"]
        if key in evidence:
            lines += [f"  - 机构：{evidence[key].get('company_evidence', '')}",
                      f"  - 线上实验：{evidence[key].get('online_ab_evidence', '')}"]
    return "\n".join(lines) + "\n"


def format_digest(prepared: dict[str, Any], date: str, overview_rows: list[str],
                  rendered_reviews: list[str], decisions: dict[str, Any] | None = None) -> str:
    if not rendered_reviews:
        raise ValueError("No completed reviews: save screening results without generating a digest")
    titles = [re.sub(r"^#{1,2} ", "", review.splitlines()[0]) for review in rendered_reviews]
    topic = " · ".join(titles[:2]) + (" 等" if len(titles) > 2 else "")
    lines = [f"# 搜广推论文速递｜{date[:4]}-{date[4:6]}-{date[6:8]}｜{topic}", "", "## 今日概览", "",
             f"- 抓取窗口：{format_window(prepared.get('window', {}))}",
             f"- cs.IR 候选：{len(prepared.get('candidates', []))}",
             f"- 大厂线上 A/B 论文：{len(rendered_reviews)}"]
    if decisions is not None:
        # Pending items and historical gaps are bookkeeping; they live in the screening record.
        lines.append("- 筛选记录：[SCREENING.md](SCREENING.md)")
    if prepared.get("coverage", {}).get("announcement_date"):
        lines.append(f"- RSS 公告日期（UTC）：{prepared['coverage']['announcement_date']}")
    if prepared.get("coverage", {}).get("status") != "covered":
        lines += ["", "> 覆盖说明：本次未认证公告完整性；入选结论仅针对已取得的候选，缺口保留补查。"]
    if prepared.get("replay"):
        lines += ["", "> 历史快照回放预览，不发布、不推进正式状态；不证明快照外的召回完整性。"]
    if overview_rows:
        lines += ["", "### 入选论文概览", "", "优先级：1 优先读，2 按需读，3 留作参考。", "",
                  "| 论文 | 优先级 | 解决的问题 | 方法增量 | 生产变更与证据 |",
                  "| --- | --- | --- | --- | --- |", *overview_rows]
    lines += ["", "---", "", "\n\n---\n\n".join(rendered_reviews), ""]
    return "\n".join(lines)


def publication_manifest(workspace: Path, prepared_path: Path, selected_path: Path, digest_path: Path | None) -> Path:
    digest_dir = digest_path.parent if digest_path else Paths(workspace, prepared_path.parent.name).digest.parent
    prepared, selected, decisions, rows, reviews, _ = validated_inputs(prepared_path, selected_path, digest_dir)
    if prepared.get("replay"):
        raise ValueError("A replay is preview-only")
    require_current_release(prepared)
    if bool(selected) != bool(digest_path):
        raise ValueError("Selected papers require a completed digest; an empty run cannot publish a digest")
    if digest_path and digest_path.read_text(encoding="utf-8") != format_digest(prepared, prepared_path.parent.name, rows, reviews, decisions):
        raise ValueError("Digest changed or is stale; assemble again before publication")
    screening_path = prepared_path.parent / "SCREENING.md"
    expected_screening = format_screening(prepared_path, selected_path, prepared, decisions).encode("utf-8")
    records = [screening_path]
    if digest_path:
        records.append(digest_path.parent / "SCREENING.md")
    if any(not path.is_file() or path.read_bytes() != expected_screening for path in records):
        raise ValueError("Screening record missing or stale; assemble again before publication")
    paths = [prepared_path, selected_path, prepared_path.parent / "state-before.json", *records]
    if digest_path:
        paths.append(digest_path)
    paths += [p for p in (prepared_path.parent / "reviews").glob("*") if p.is_file()]
    paths += [workspace / path for path in prepared.get("source_paths", [])]
    for paper in selected:
        paper_dir = prepared_path.parent / "papers" / paper["versioned_id"]
        manifest = load_json(paper_dir / "manifest.json", {})
        paths += [Path(x["path"]) for x in manifest.get("selected_figures", [])]
        evidence = {key: manifest[key] for key in ("status", "checks", "visual_review", "source_url", "figure_omission_reason")
                    if key in manifest}
        evidence["versioned_id"] = paper["versioned_id"]
        evidence["selected_figures"] = [{**x, "path": repository_path(Path(x["path"]), workspace)}
                                        for x in manifest.get("selected_figures", [])]
        atomic_write_json(paper_dir / "review-evidence.json", evidence)
        paths.append(paper_dir / "review-evidence.json")
    value = make_publication_manifest(workspace, digest_path, paths, prepared_path.parent.name, prepared.get("skill", {}))
    path = prepared_path.parent / "publication-manifest.json"
    atomic_write_json(path, value)
    return path


def require_current_release(prepared: dict) -> dict:
    skill = release_identity(Path(__file__).resolve().parent.parent)
    identity = {"version": skill["version"], "fingerprint": skill["fingerprint"]}
    if prepared.get("skill") != identity:
        raise ValueError("Run uses another skill release; replay in isolation instead of mixing versions")
    return identity


def finish(workspace: Path, prepared_path: Path, digest_path: Path | None, selected_path: Path,
           *, preview: bool = False) -> Path:
    """Validate a local preview. Durable completion belongs only to the publisher."""
    if not preview:
        raise ValueError("finish is preview-only; complete runs through the verified publisher")
    digest_dir = digest_path.parent if digest_path else Paths(workspace, prepared_path.parent.name).digest.parent
    prepared, selected, decisions, rows, reviews, restored = validated_inputs(
        prepared_path, selected_path, digest_dir, allow_restored=True)
    if bool(selected) != bool(digest_path):
        raise ValueError("Selected papers require a completed digest; an empty run cannot publish a digest")
    if digest_path and (not digest_path.is_file() or digest_path.read_text(encoding="utf-8") !=
                        format_digest(prepared, prepared_path.parent.name, rows, reviews, decisions)):
        raise ValueError("digest differs from current inputs; run assemble again")
    # An isolated historical preview may use current validators without publishing.
    identity = prepared.get("skill", {}) if restored or prepared.get("replay") else require_current_release(prepared)
    report = prepared_path.parent / "preview-run.json"
    atomic_write_json(report, {
        "status": "validated_preview", "published": False, "state_updated": False,
        "selected_versions": [paper["versioned_id"] for paper in selected],
        "counts": {status: sum(item["status"] == status for item in decisions.values())
                   for status in ("selected", "excluded", "pending")},
        "coverage": prepared.get("coverage", {}), "skill": identity,
        "digest_sha256": hashlib.sha256(digest_path.read_bytes()).hexdigest() if digest_path else None,
        "checked_at": datetime.now(UTC).isoformat(),
    })
    return report


def committed_reviews(workspace: Path, prepared_path: Path, selected_path: Path) -> dict | None:
    prepared = load_json(prepared_path, {})
    publication = load_json(prepared_path.parent / "publication-manifest.json", {})
    # A completed run is anchored by state. Local PDF extracts are not archived.
    state = read_state(workspace / "runtime/state.json")
    run_id = prepared_path.parent.name
    record = state["completed_runs"].get(run_id)
    if record is None:
        return None
    if publication.get("run_id") != run_id or record.get("publication_manifest_sha256") != json_hash(publication):
        raise ValueError("Expected the committed publication manifest")
    files = {x["path"]: x for x in publication.get("files", [])}
    for path in (prepared_path, selected_path):
        if files.get(repository_path(path, workspace), {}).get("sha") != blob_sha(path.read_bytes()):
            raise ValueError("Review inputs differ from the published manifest")
    verified = {}
    for paper in read_selected(prepared, selected_path):
        directory = prepared_path.parent / "papers" / paper["versioned_id"]
        path = directory / "review-evidence.json"
        expected = files.get(repository_path(path, workspace), {})
        data = path.read_bytes()
        if expected.get("sha") != blob_sha(data) or expected.get("size") != len(data):
            raise ValueError("Review evidence differs from the published manifest")
        evidence = json.loads(data)
        if evidence.get("versioned_id") != paper["versioned_id"] or evidence.get("status") != "visual_review_passed":
            raise ValueError("Invalid prior review evidence")
        for figure in evidence.get("selected_figures", []):
            target = workspace / figure["path"]
            if repository_path(target, workspace) != figure["path"]:
                raise ValueError("Unsafe evidence asset path")
            figure["path"] = str(target.resolve())
        verified[paper["versioned_id"]] = {**evidence, "paper": paper, "restored_from_verified_run": True}
    return verified


def restore_review_evidence(workspace: Path, prepared_path: Path, selected_path: Path) -> Path:
    verified = committed_reviews(workspace, prepared_path, selected_path)
    if verified is None:
        raise ValueError("Cannot restore an uncommitted run")
    for key, evidence in verified.items():
        atomic_write_json(prepared_path.parent / "papers" / key / "manifest.json", evidence)
    return prepared_path.parent
