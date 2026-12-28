"""Paper evidence, materialization and content validation."""
from __future__ import annotations

from datetime import datetime
import hashlib
from html import unescape
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Iterable
from common import ARXIV_ID_PATTERN, SUCCESS_STATUSES, UTC, atomic_write_bytes, atomic_write_json, atomic_write_text, base_arxiv_id, extract_arxiv_id, load_json, markdown_headings, source_coverage, title_similarity
from sources import request_bytes


class IdentityReviewRequired(ValueError):
    """The current source needs identity review rather than another download retry."""


def html_to_markdown(paper: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    try:
        payload, final_url, content_type = request_bytes(paper["html_url"], attempts=2)
    except RuntimeError as exc:
        return {"status": "unavailable", "source_url": paper["html_url"], "error": str(exc)}
    if "html" not in content_type.lower() or b"<html" not in payload[:1200].lower():
        return {"status": "unavailable", "source_url": final_url, "error": "Response is not HTML"}
    soup = BeautifulSoup(payload, "html.parser")
    page_text = soup.get_text(" ", strip=True)
    found_id = extract_arxiv_id(
        (re.search(rf"arXiv:({ARXIV_ID_PATTERN})", page_text, re.I) or ["", ""])[1]
    )
    title_node = soup.select_one("h1.ltx_title_document") or soup.find("h1")
    detected_title = title_node.get_text(" ", strip=True) if title_node else ""
    detected_title = re.sub(r"^Title:\s*", "", detected_title, flags=re.I)
    abstract_node = soup.select_one(".ltx_abstract")
    detected_abstract = abstract_node.get_text(" ", strip=True) if abstract_node else ""
    article = soup.select_one("article") or soup.select_one("main")
    if article is None:
        return {"status": "unavailable", "source_url": final_url, "error": "HTML has no article"}
    warnings = len(soup.select(".ltx_ERROR, .ltx_missing, .ltx_note_error"))
    warnings += len(re.findall(r"conversion (?:error|failed)", page_text, re.I))
    markdown = markdownify(str(article), heading_style="ATX", bullets="-")
    markdown = re.sub(r"\n{4,}", "\n\n\n", markdown).strip()
    checks = {
        "expected_versioned_id": paper["versioned_id"],
        "detected_versioned_id": found_id,
        "version_match": found_id.lower() == paper["versioned_id"].lower(),
        "title_similarity": round(title_similarity(paper["title"], detected_title), 4),
        "abstract_coverage": round(source_coverage(paper["abstract"], detected_abstract), 4),
        "characters": len(markdown),
        "conversion_warning_count": warnings,
    }
    ok = (
        checks["version_match"]
        and checks["title_similarity"] >= 0.82
        and checks["abstract_coverage"] >= 0.65
        and len(markdown) >= 4000
        and warnings == 0
    )
    path = output_dir / ("paper.md" if ok else "paper-html-unverified.md")
    atomic_write_text(
        path,
        f"<!-- source: {final_url}; arXiv: {paper['versioned_id']} -->\n\n{markdown}\n",
    )
    return {
        "method": "arxiv_html",
        "status": "verified" if ok else "needs_manual_review",
        "markdown_path": str(path.resolve()),
        "source_url": final_url,
        "checks": checks,
    }


def ensure_pdf(paper: dict[str, Any], output_dir: Path) -> Path:
    import pymupdf
    path = output_dir / f"{paper['versioned_id']}.pdf"
    if not path.is_file():
        errors = []
        for url in dict.fromkeys((paper["pdf_url"], f"https://export.arxiv.org/pdf/{paper['versioned_id']}")):
            try:
                payload, final_url, _ = request_bytes(url, attempts=2)
                if not payload.startswith(b"%PDF") or extract_arxiv_id(final_url) != paper["versioned_id"]:
                    raise ValueError("PDF response or exact version mismatch")
                atomic_write_bytes(path, payload)
                break
            except (RuntimeError, ValueError) as exc:
                errors.append(str(exc))
        else:
            raise RuntimeError("PDF unavailable: " + " | ".join(errors))
    with pymupdf.open(path) as doc:
        if not doc.page_count:
            raise ValueError("PDF has no pages")
        pdf_identity(doc, paper)
    return path


def pdf_identity(doc: Any, paper: dict[str, Any]) -> str:
    """Bind PDF bytes to the exact version; return the evidence used.

    arXiv stamps TeX-built PDFs only, so author-uploaded PDFs carry no margin
    stamp. Those are accepted only when the bytes came from the exact-version
    URL (checked at download) and the first pages reproduce the recorded title
    and abstract. A stamp naming another version always needs manual review.
    """
    detected = pdf_version_id(doc[0])
    if detected:
        if detected.lower() != paper["versioned_id"].lower():
            raise IdentityReviewRequired(f"PDF version mismatch: expected {paper['versioned_id']}, found {detected}")
        return "pdf_stamp"
    first = doc[0].get_text("text", sort=True)
    lead = first + "\n" + (doc[1].get_text("text", sort=True) if doc.page_count > 1 else "")
    if (title_similarity(paper.get("title", ""), first) >= 0.82
            and source_coverage(paper.get("abstract", ""), lead) >= 0.65):
        return "exact_url_title_abstract"
    raise IdentityReviewRequired("PDF own version stamp unavailable and first pages do not match the "
                                 "recorded title/abstract; manual identity review required")


def pdf_version_id(page: Any) -> str:
    """Read arXiv's standalone first-page margin stamp, never bibliography IDs."""
    ids = set()
    width, height = page.rect.width, page.rect.height
    for x0, y0, x1, y1, text, *_ in page.get_text("blocks"):
        if not (x1 <= width * .10 or x0 >= width * .90 or
                y1 <= height * .10 or y0 >= height * .90):
            continue
        match = re.fullmatch(
            rf"\s*arXiv:\s*({ARXIV_ID_PATTERN})\s*(?:\[[^\]\n]+\])?"
            r"\s*(?:\d{1,2}\s+[A-Za-z]{3}\s+\d{4})?\s*", text, re.I,
        )
        if match and re.search(r"v\d+$", match[1], re.I):
            ids.add(match[1])
    if len(ids) > 1:
        raise IdentityReviewRequired("PDF contains conflicting own version stamps")
    return next(iter(ids), "")


def source_hashes(result: dict[str, Any]) -> dict[str, str]:
    """Bind cached extraction and review to the bytes actually read."""
    paths = {key: result.get(key) for key in ("pdf_path", "markdown_path")}
    paths["first_page_path"] = result.get("industry_signals", {}).get("first_page_path")
    return {key: hashlib.sha256(Path(path).read_bytes()).hexdigest()
            for key, path in paths.items() if path}


def sources_unchanged(result: dict[str, Any]) -> bool:
    try:
        recorded = result.get("source_hashes", {})
        return set(recorded) == {"pdf_path", "markdown_path", "first_page_path"} and recorded == source_hashes(result)
    except OSError:
        return False


def extract_pdf_text(pdf_path: Path) -> tuple[list[str], str]:
    import pymupdf
    # Poppler reads local bytes; fallback stays inside PyMuPDF, without layout/OCR services.
    if shutil.which("pdftotext"):
        result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
                                capture_output=True, text=True, timeout=90)
        if result.returncode == 0:
            pages = result.stdout.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
            return pages, "pdf_poppler"
    with pymupdf.open(pdf_path) as doc:
        return [page.get_text("text", sort=True) for page in doc], "pdf_pymupdf_text"


def screen_candidates(prepared_path: Path, shortlist_path: Path) -> Path:
    prepared = load_json(prepared_path, {})
    rows = []
    for paper in read_selected(prepared, shortlist_path):
        directory = prepared_path.parent / "papers" / paper["versioned_id"]
        directory.mkdir(parents=True, exist_ok=True)
        result = {"paper": paper}
        try:
            result = pdf_source(paper, directory)
        except IdentityReviewRequired as exc:
            result.update(status="unavailable", error=str(exc), retry="manual")
        except Exception as exc:
            result.update(status="unavailable", error=str(exc), retry="automatic")
        atomic_write_json(directory / "screening.json", result)
        rows.append({"versioned_id": paper["versioned_id"], "status": result["status"],
                     "screening_path": str(directory / "screening.json")})
    path = prepared_path.parent / "screening-index.json"
    atomic_write_json(path, {"papers": rows})
    return path


def pdf_source(paper: dict[str, Any], directory: Path) -> dict[str, Any]:
    """One PDF extraction shared by screening, materialization and signals."""
    import pymupdf
    cached = load_json(directory / "screening.json", {})
    if cached.get("paper", {}).get("versioned_id") == paper["versioned_id"] and sources_unchanged(cached):
        return cached
    pdf = ensure_pdf(paper, directory)
    pages, method = extract_pdf_text(pdf)
    text = "\n\n".join(f"# PDF 第 {i} 页\n\n{x}" for i, x in enumerate(pages, 1))
    atomic_write_text(directory / "screening.txt", text)
    with pymupdf.open(pdf) as doc:
        atomic_write_text(directory / "first-page.txt", doc[0].get_text("text", sort=True))
        checks = {"expected_versioned_id": paper["versioned_id"], "detected_versioned_id": pdf_version_id(doc[0]),
                  "version_match": True, "identity_method": pdf_identity(doc, paper), "page_count": doc.page_count, "characters": len(text),
                  "abstract_coverage": source_coverage(paper.get("abstract", ""), " ".join(pages[:2])),
                  "replacement_character_ratio": text.count("�") / max(1, len(text)),
                  "extracted_pages": len(pages), "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}
    result = {"paper": paper, "status": "available", "method": method, "checks": checks,
              "pdf_path": str(pdf.resolve()), "markdown_path": str((directory / "screening.txt").resolve()),
              "pdf_sha256": checks["pdf_sha256"]}
    result["industry_signals"] = collect_industry_signals(paper, directory, result)
    result["source_hashes"] = source_hashes(result)
    result["sources"] = {name: {"path": f"papers/{paper['versioned_id']}/{name}",
                               "sha256": hashlib.sha256((directory / name).read_bytes()).hexdigest()}
                         for name in ("first-page.txt", "screening.txt")}
    atomic_write_json(directory / "screening.json", result)
    return result


def pdf_to_markdown(paper: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    import pymupdf
    source = pdf_source(paper, output_dir)
    pdf_path = Path(source["pdf_path"])
    with pymupdf.open(pdf_path) as doc:
        preview = output_dir / "page-1.png"
        doc[0].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).save(preview)
    checks = source["checks"]
    ok = checks["extracted_pages"] == checks["page_count"] and checks["abstract_coverage"] >= 0.45 and checks["replacement_character_ratio"] < 0.002 and checks["characters"] >= 1000
    return {**source, "status": "awaiting_visual_review" if ok else "needs_manual_review",
            "preview_paths": [str(preview.resolve())], "rendered_pdf_sha256": checks["pdf_sha256"],
            "source_url": paper["pdf_url"], "checks": checks}


def collect_industry_signals(paper: dict[str, Any], output_dir: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Collect evidence for later agent review; do not make the industry decision here."""
    final_url = paper["pdf_url"]
    first_page_path = output_dir / "first-page.txt"
    first_page = first_page_path.read_text(encoding="utf-8")
    emails = sorted(set(re.findall(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", first_page, re.I)))
    domains = sorted({email.rsplit("@", 1)[1].lower() for email in emails})
    ignored_local_parts = {"permissions", "copyright", "rights", "support"}
    author_emails = [
        email for email in emails
        if email.split("@", 1)[0].lower() not in ignored_local_parts
    ]

    markdown_path = Path(result.get("markdown_path", ""))
    body = markdown_path.read_text(encoding="utf-8") if markdown_path.is_file() else ""
    body = re.split(r"(?im)^#{1,3}\s+(?:references|bibliography)\b", body, maxsplit=1)[0]
    pattern = re.compile(
        r"(?i)online\s+(?:a\s*/?\s*b\s+tests?|experiments?)|"
        r"a\s*/?\s*b\s+tests?|production\s+(?:traffic|system|deployment)|"
        r"live\s+traffic|deployed\s+(?:in|to)\s+production"
    )
    snippets = []
    for match in pattern.finditer(body):
        snippet = re.sub(r"\s+", " ", body[max(0, match.start() - 220):match.end() + 420]).strip()
        if snippet not in snippets:
            snippets.append(snippet)
        if len(snippets) >= 8:
            break
    return {
        "status": "ready",
        "pdf_url": final_url or paper["pdf_url"],
        "first_page_path": str(first_page_path.resolve()),
        "emails": emails,
        "email_domains": domains,
        "likely_author_emails": author_emails,
        "likely_author_email_domains": sorted(
            {email.rsplit("@", 1)[1].lower() for email in author_emails}
        ),
        "online_ab_candidate_snippets": snippets,
    }


def resolve_selected(prepared: dict[str, Any], requested: Iterable[str]) -> list[dict[str, Any]]:
    by_version = {paper["versioned_id"].lower(): paper for paper in prepared.get("candidates", [])}
    by_base: dict[str, list[dict[str, Any]]] = {}
    for paper in prepared.get("candidates", []):
        by_base.setdefault(base_arxiv_id(paper["versioned_id"]).lower(), []).append(paper)
    selected = []
    for value in requested:
        paper_id = extract_arxiv_id(value).lower()
        if paper_id in by_version:
            selected.append(by_version[paper_id])
        elif paper_id in by_base and len(by_base[paper_id]) == 1:
            selected.append(by_base[paper_id][0])
        else:
            raise ValueError(f"paper is not an unambiguous candidate: {value}")
    unique = {paper["versioned_id"]: paper for paper in selected}
    return list(unique.values())


def read_selected(
    prepared: dict[str, Any], selected_path: Path, *, require_evidence: bool = False,
    archived: bool = False,
) -> list[dict[str, Any]]:
    payload = load_json(selected_path, {})
    values = payload.get("paper_ids")
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError("selected.json must contain a paper_ids list")
    selected = resolve_selected(prepared, values)
    if require_evidence:
        evidence = payload.get("evidence", {})
        if not isinstance(evidence, dict):
            raise ValueError("selected.json evidence must be an object")
        for paper in selected:
            versioned_id = paper["versioned_id"]
            item = evidence.get(versioned_id)
            if not isinstance(item, dict):
                raise ValueError(f"{versioned_id}: selected evidence is missing")
            if item.get("large_tech_company") != "yes":
                raise ValueError(f"{versioned_id}: large tech company evidence is not verified")
            if item.get("online_ab") != "yes":
                raise ValueError(f"{versioned_id}: production online A/B evidence is not verified")
            if not str(item.get("company", "")).strip():
                raise ValueError(f"{versioned_id}: selection evidence field is missing: company")
            for field in ("company_evidence", "online_ab_evidence"):
                if len(str(item.get(field, "")).strip()) < 6:
                    raise ValueError(f"{versioned_id}: selection evidence field is missing: {field}")
            for field in ("company_source", "online_ab_source"):
                validate_evidence_source(selected_path.parent, versioned_id, item.get(field, {}), archived=archived)
    return selected


def materialize(
    prepared_path: Path,
    skill_root: Path,
    selected_path: Path,
) -> Path:
    prepared = load_json(prepared_path, {})
    selected = read_selected(prepared, selected_path)
    index_path = prepared_path.parent / "materialized.json"
    # This index describes the current shortlist, not every paper ever
    # materialized in the run directory. Keeping stale entries here can leak a
    # previous shortlist into downstream selection and review.
    indexed: dict[str, dict[str, Any]] = {}
    for paper in selected:
        output_dir = prepared_path.parent / "papers" / paper["versioned_id"]
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest = output_dir / "manifest.json"
        result = reusable_materialization(manifest, paper)
        if result is None:
            try:
                result = html_to_markdown(paper, output_dir)
            except Exception as exc:
                result = {"status": "unavailable", "source_url": paper["html_url"], "error": str(exc)}
            html_attempt = result
            try:
                if result["status"] != "verified":
                    result = pdf_to_markdown(paper, output_dir)
                    result["html_attempt"] = html_attempt
                else:
                    source = pdf_source(paper, output_dir)
                    result["pdf_path"] = source["pdf_path"]
                    result["industry_signals"] = source["industry_signals"]
                result["source_hashes"] = source_hashes(result)
            except Exception as exc:
                result = {"method": "unavailable", "status": "needs_manual_review", "error": str(exc),
                          "html_attempt": html_attempt}
            result["paper"] = paper
        atomic_write_json(manifest, result)
        indexed[paper["versioned_id"]] = {
            "versioned_id": paper["versioned_id"],
            "manifest_path": str(manifest.resolve()),
            "status": result["status"],
            "method": result["method"],
        }
    atomic_write_json(
        index_path,
        {"generated_at": datetime.now(UTC).isoformat(), "papers": list(indexed.values())},
    )
    orders = []
    for item in indexed.values():
        manifest = load_json(Path(item["manifest_path"]), {})
        if manifest.get("status") in {"verified", "awaiting_visual_review", "visual_review_passed"}:
            versioned_id = item["versioned_id"]
            orders.append(
                {
                    "versioned_id": versioned_id,
                    "title": manifest.get("paper", {}).get("title", ""),
                    "manifest_path": item["manifest_path"],
                    "markdown_path": manifest.get("markdown_path", ""),
                    "preview_paths": manifest.get("preview_paths", []),
                    "status": manifest.get("status"),
                    "ready": manifest.get("status") == "visual_review_passed",
                    "review_guide": str((skill_root / "references" / "paper-review-guide.md").resolve()),
                    "metadata_path": str((prepared_path.parent / "reviews" / f"{versioned_id}.json").resolve()),
                    "output_path": str((prepared_path.parent / "reviews" / f"{versioned_id}.md").resolve()),
                }
            )
    orders_path = prepared_path.parent / "work-orders.json"
    atomic_write_json(orders_path, {"papers": orders})
    return index_path


def reusable_materialization(manifest_path: Path, paper: dict[str, Any]) -> dict[str, Any] | None:
    """Reuse complete artifacts for the exact paper version during a rerun."""
    manifest = load_json(manifest_path, {})
    if manifest.get("paper", {}).get("versioned_id") != paper.get("versioned_id"):
        return None
    if manifest.get("status") not in {
        "verified", "awaiting_visual_review", "visual_review_passed",
    }:
        return None
    if not sources_unchanged(manifest):
        return None
    manifest["paper"] = paper
    manifest["reused_at"] = datetime.now(UTC).isoformat()
    return manifest


def render_pages(manifest_path: Path, page_spec: str) -> list[Path]:
    import pymupdf

    manifest = load_json(manifest_path, {})
    pdf_path = Path(manifest.get("pdf_path", ""))
    if not pdf_path.is_file():
        raise ValueError("manifest has no readable PDF")
    document = pymupdf.open(pdf_path)
    pages = sorted({int(value) for value in re.findall(r"\d+", page_spec)})
    if not pages or any(page < 1 or page > document.page_count for page in pages):
        document.close()
        raise ValueError("invalid page selection")
    outputs = []
    for page in pages:
        path = manifest_path.parent / f"page-{page}.png"
        document[page - 1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).save(path)
        outputs.append(path.resolve())
    document.close()
    pdf_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    if manifest.get("rendered_pdf_sha256") != pdf_hash:
        manifest["preview_paths"] = []
    manifest["rendered_pdf_sha256"] = pdf_hash
    manifest["preview_paths"] = sorted(
        {str(Path(value).resolve()) for value in manifest.get("preview_paths", [])} | {str(path) for path in outputs}
    )
    atomic_write_json(manifest_path, manifest)
    return outputs


def extract_figure(
    manifest_path: Path,
    page_number: int,
    clip_spec: str,
    output_path: Path,
    caption: str,
) -> Path:
    """Render a visually selected PDF region and record its source in the manifest."""
    import pymupdf

    manifest = load_json(manifest_path, {})
    pdf_path = Path(manifest.get("pdf_path", ""))
    if not pdf_path.is_file():
        raise ValueError("manifest has no readable PDF")
    if len(caption.strip()) < 4:
        raise ValueError("figure caption is too short")
    try:
        coordinates = [float(value.strip()) for value in clip_spec.split(",")]
    except ValueError as exc:
        raise ValueError("clip must contain four comma-separated PDF coordinates") from exc
    if len(coordinates) != 4:
        raise ValueError("clip must contain four comma-separated PDF coordinates")

    document = pymupdf.open(pdf_path)
    try:
        if page_number < 1 or page_number > document.page_count:
            raise ValueError("invalid figure page")
        page = document[page_number - 1]
        clip = pymupdf.Rect(*coordinates)
        if clip.is_empty or clip.is_infinite or not page.rect.contains(clip):
            raise ValueError("figure clip is outside the PDF page")
        output_path = output_path.resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        page.get_pixmap(matrix=pymupdf.Matrix(3, 3), clip=clip, alpha=False).save(output_path)
    finally:
        document.close()

    figure = {
        "path": str(output_path),
        "page": page_number,
        "clip": coordinates,
        "caption": caption.strip(),
        "source": f"PDF Figure on page {page_number}",
    }
    existing = [
        item for item in manifest.get("selected_figures", [])
        if Path(item.get("path", "")).resolve() != output_path
    ]
    manifest["selected_figures"] = existing + [figure]
    atomic_write_json(manifest_path, manifest)
    return output_path


def approve_visual_review(manifest_path: Path, page_spec: str, note: str) -> Path:
    manifest = load_json(manifest_path, {})
    if manifest.get("status") not in SUCCESS_STATUSES | {"awaiting_visual_review"}:
        raise ValueError(f"manifest cannot be approved from status {manifest.get('status')}")
    if not sources_unchanged(manifest):
        raise ValueError("Source bytes changed; materialize and render again before visual review")
    pages = sorted({int(value) for value in re.findall(r"\d+", page_spec)})
    # Verified HTML still needs PDF/figure visual checks. Its HTML checks have
    # no page_count, so validate pages against the actual local PDF for both paths.
    import pymupdf
    pdf_path = Path(manifest.get("pdf_path", ""))
    if not pdf_path.is_file():
        raise ValueError("visual review requires the current local PDF")
    with pymupdf.open(pdf_path) as document:
        page_count = document.page_count
    required = {1} | {int(x["page"]) for x in manifest.get("selected_figures", [])}
    if not required.issubset(pages) or any(p < 1 or p > page_count for p in pages):
        raise ValueError("Review page 1 and all selected figure pages; use actual evidence pages")
    rendered = set(manifest.get("preview_paths", []))
    missing = [page for page in pages if not (manifest_path.parent / f"page-{page}.png").is_file()
               or str((manifest_path.parent / f"page-{page}.png").resolve()) not in rendered]
    if missing:
        raise ValueError(f"rendered pages are missing: {missing}")
    if manifest.get("rendered_pdf_sha256") != manifest["source_hashes"]["pdf_path"]:
        raise ValueError("Rendered pages are stale; render the current PDF before visual review")
    if len(note.strip()) < 12:
        raise ValueError("visual review note is too short")
    manifest["status"] = "visual_review_passed"
    manifest["visual_review"] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "checked_pages": pages,
        "pdf_page_count": page_count,
        "pdf_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        "note": note.strip(),
        "source_hashes": manifest["source_hashes"],
    }
    atomic_write_json(manifest_path, manifest)
    orders_path = manifest_path.parents[2] / "work-orders.json"
    if orders_path.is_file():
        orders = load_json(orders_path, {"papers": []})
        versioned_id = manifest.get("paper", {}).get("versioned_id")
        for order in orders.get("papers", []):
            if order.get("versioned_id") == versioned_id:
                order["status"] = "visual_review_passed"
                order["ready"] = True
        atomic_write_json(orders_path, orders)
    return manifest_path


def validate_paper_metadata(metadata: Any) -> list[str]:
    if not isinstance(metadata, dict):
        return ["paper metadata must be a JSON object"]
    errors = []
    expected = {"affiliations", "direction", "keywords", "abstract_translation", "reading_guide"}
    missing = expected - set(metadata)
    extra = set(metadata) - expected - {"short_title"}
    if missing:
        errors.append(f"paper metadata is missing fields: {', '.join(sorted(missing))}")
    if extra:
        errors.append(f"paper metadata has unsupported fields: {', '.join(sorted(extra))}")

    if "short_title" in metadata:
        title = metadata["short_title"]
        if not isinstance(title, str) or not title.strip() or len(title) > 80 or len(title.splitlines()) != 1:
            errors.append("short_title must be a non-empty single line of at most 80 characters")

    affiliations = metadata.get("affiliations")
    if not isinstance(affiliations, list) or not affiliations or not all(
        isinstance(value, str) and value.strip() for value in affiliations
    ):
        errors.append("affiliations must be a non-empty list of names")
    direction = metadata.get("direction")
    if not isinstance(direction, str) or not direction.strip():
        errors.append("direction must be a non-empty string")
    elif direction.strip() in {"搜索", "广告", "推荐"}:
        errors.append("direction is too broad")
    keywords = metadata.get("keywords")
    if not isinstance(keywords, list) or not 3 <= len(keywords) <= 6 or not all(
        isinstance(value, str) and value.strip() for value in keywords
    ):
        errors.append("keywords must contain 3 to 6 non-empty phrases")
    elif len({value.strip() for value in keywords}) != len(keywords):
        errors.append("keywords must be unique")
    translation = metadata.get("abstract_translation")
    if not isinstance(translation, str) or not translation.strip():
        errors.append("abstract_translation must be a non-empty string")
    elif not re.search(r"[\u4e00-\u9fff]", translation):
        errors.append("abstract_translation must contain Chinese text")
    guide = metadata.get("reading_guide", {})
    if not isinstance(guide, dict):
        errors.append("reading_guide must be an object")
    else:
        for field in ("problem", "increment", "production_change"):
            if not isinstance(guide.get(field), str) or not guide[field].strip():
                errors.append(f"reading_guide.{field} is required")
        if guide.get("priority") not in (1, 2, 3):
            errors.append("reading_guide.priority must be 1, 2 or 3")
    return errors


# Section headings: a fixed label for navigation, plus an optional short
# declarative subtitle for this paper's point, e.g. "关键方法｜按查询选择缓存深度".
SECTION_LABELS = ("问题与洞察", "关键方法", "实验结论", "线上收益", "适用边界")
REQUIRED_SECTIONS = ("问题与洞察", "关键方法", "线上收益")
# Every label appears once; a multi-component method splits into free sub-headings
# under its single 关键方法 section instead of repeating the label.
SUBTITLE_MAX = 24
SUBHEADING_MAX = 30
# 关键方法 must explain input, new computation and output; 11-05 reviews that
# collapsed each method to one paragraph ran 190–340 characters.
METHOD_MIN_CHARS = 500


def method_characters(review: str) -> int:
    """Non-whitespace characters under 关键方法, excluding headings and images."""
    lines = review.split("\n")
    headings = markdown_headings(review)
    top = min((level for _, level, _ in headings), default=0)
    total = 0
    for index, (start, level, text) in enumerate(headings):
        if level != top or text.split("｜", 1)[0] != "关键方法":
            continue
        end = next((line for line, lvl, _ in headings[index + 1:] if lvl <= top), len(lines))
        sub = {line for line, _, _ in headings if start < line < end}
        total += sum(len(re.sub(r"\s", "", lines[i])) for i in range(start + 1, end)
                     if i not in sub and not re.match(r"\s*!\[", lines[i]))
    return total


def validate_review_depth(review: str) -> list[str]:
    count = method_characters(review)
    if count < METHOD_MIN_CHARS:
        return [f"关键方法 has {count} characters; explain input, new computation and output "
                f"(with the core formula when the paper has one) in at least {METHOD_MIN_CHARS}"]
    return []


def validate_review_structure(review: str) -> list[str]:
    errors = []
    if not review.strip():
        errors.append("review is empty")
    if re.search(r"(?m)^#[ \t]+", review):
        errors.append("title comes from metadata; do not repeat a level-1 heading")
    if re.search(r"(?m)^#{1,6}[ \t]+📄 论文信息", review):
        errors.append("information card comes from metadata; do not handwrite it")
    headings = markdown_headings(review)
    top = min((level for _, level, _ in headings), default=0)
    labels = []
    pattern = "(" + "|".join(SECTION_LABELS) + ")(?:｜(.+))?"
    for _, level, text in headings:
        if level != top:
            if len(text) > SUBHEADING_MAX:
                errors.append(f"sub-heading longer than {SUBHEADING_MAX} characters: {text}")
            continue
        match = re.fullmatch(pattern, text)
        if not match:
            errors.append("section heading must be 「标签」 or 「标签｜小标题」 with 标签 in "
                          + "/".join(SECTION_LABELS) + f": {text}")
            continue
        subtitle = (match.group(2) or "").strip()
        if match.group(2) is not None and not 2 <= len(subtitle) <= SUBTITLE_MAX:
            errors.append(f"section subtitle must be 2–{SUBTITLE_MAX} characters: {text}")
        if re.search(r"[?？!！]", subtitle):
            errors.append(f"section subtitle states a point; no rhetorical question or exclamation: {text}")
        labels.append(match.group(1))
    order = [SECTION_LABELS.index(label) for label in labels]
    if order != sorted(order):
        errors.append("sections must follow the order " + " → ".join(SECTION_LABELS))
    for label in SECTION_LABELS:
        if labels.count(label) > 1:
            hint = ("; put each component under one 关键方法 as a sub-heading"
                    if label == "关键方法" else "")
            errors.append(f"section {label} appears more than once{hint}")
    missing = [label for label in REQUIRED_SECTIONS if label not in labels]
    if missing:
        errors.append("review needs sections: " + "、".join(missing))
    return errors


def _math_fences(markdown: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Keep math fences for validation; ignore ordinary code, including examples."""
    visible, expressions, errors, body = [], [], [], []
    fence, language, start = "", "", 0
    for number, line in enumerate(markdown.splitlines(keepends=True), 1):
        if fence:
            visible.append("\n")
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) +
                            "{" + str(len(fence)) + r",}[ \t]*", line.rstrip("\r\n")):
                if language == "math":
                    expressions.append({"tex": "".join(body), "display": True})
                fence, body = "", []
            else:
                body.append(line)
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)", line)
        if match:
            fence, language, start = match.group(1), match.group(2).strip(), number
            visible.append("\n")
        else:
            visible.append(line)
    if fence and language == "math":
        errors.append(f"line {start}: math fence is not closed")
    return "".join(visible), expressions, errors


def lint_markdown_math(markdown: str) -> list[str]:
    text, expressions, errors = _math_fences(markdown)

    def protected_inline(match):
        expressions.append({"tex": match.group(1), "display": False})
        return " " * len(match.group(0))

    # These code spans are math on GitHub, so validate them before removing code.
    for number, line in enumerate(text.splitlines(), 1):
        without_code = re.sub(r"(`+).*?\1(?!`)", "", line)
        if line.lstrip().startswith("|") and "$" in without_code:
            errors.append(f"line {number}: math is not allowed in Markdown tables")
    text = re.sub(r"(?<!\\)\$`([^`\n]+)`\$", protected_inline, text)
    text = re.sub(r"(`+).*?\1(?!`)", "", text)
    if re.search(r"\\[()[\]]", text):
        errors.append("use fenced math blocks or $`...`$ instead of escaped LaTeX delimiters")
    for number, line in enumerate(text.splitlines(), 1):
        if "$$" in line:
            errors.append(f"line {number}: use a fenced math block instead of $$; GitHub Markdown can alter TeX")
            continue
        if len(re.findall(r"(?<!\\)\$", line)) % 2:
            errors.append(f"line {number}: inline math delimiters are unbalanced")
        for match in re.finditer(r"(?<!\\)\$((?:\\.|[^$\\\n])+?)(?<!\\)\$", line):
            tex = match.group(1)
            if re.search(r"\\[^\w\s]|[<>&*]|(?<=})_", tex):
                errors.append(f"line {number}: protect Markdown-sensitive inline math with $`...`$")
            expressions.append({"tex": tex, "display": False})
    # GitHub's browser component parses textContent as HTML before MathJax.
    # Even fenced/protected math must therefore avoid tags and HTML entities.
    for number, item in enumerate(expressions, 1):
        if "<" in item["tex"] or unescape(item["tex"]) != item["tex"]:
            errors.append(
                f"formula {number}: use TeX commands such as \\lt instead of literal < or HTML entities; "
                "GitHub reparses formula text as HTML"
            )
    if any(re.search(r"\\operatorname\b", item["tex"]) for item in expressions):
        errors.append("\\operatorname is outside the digest compatibility profile; use \\mathrm for fixed names")
    if any(item["display"] and re.search(r"(?m)\\{2,}[ \t]*$", item["tex"])
           for item in expressions):
        errors.append(r"write line-ending TeX row breaks as \\[0pt]; GitHub can escape trailing backslashes")
    if not errors and expressions:
        errors.extend(validate_math_syntax(expressions))
    return errors


def validate_math_syntax(expressions: list[dict[str, Any]]) -> list[str]:
    node = os.environ.get("CODEX_PRIMARY_RUNTIME_NODE") or shutil.which("node")
    if not node:
        return ["Node/KaTeX unavailable: cannot certify formula syntax"]
    try:
        result = subprocess.run([node, str(Path(__file__).with_name("validate_math.cjs"))],
                                input=json.dumps(expressions), text=True, capture_output=True, timeout=20)
        if result.returncode not in (0, 1):
            return [result.stderr.strip() or "math parser unavailable"]
        return json.loads(result.stdout)["errors"]
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return [f"math parser failed: {exc}"]


def validate_figures(review: str, manifest: dict[str, Any], digest_dir: Path) -> list[str]:
    errors = []
    figures = re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", review)
    selected = manifest.get("selected_figures", [])
    if not isinstance(selected, list) or any(not isinstance(x, dict) or not x.get("path") for x in selected):
        return ["manifest selected_figures must contain asset paths"]
    if len(figures) > 2:
        errors.append("review supports at most 2 useful figures")
    if not figures:
        errors.append("every review needs at least one original PDF figure (method, system or flow); "
                      "crop a sub-panel when the full figure is dense")
    registered = {Path(x["path"]).resolve() for x in selected}
    referenced = []
    for alt, target in figures:
        if not alt.strip():
            errors.append("review figure is missing descriptive alt text")
        path = Path(target)
        if re.match(r"(?:https?|data):", target, re.I) or path.is_absolute() or ".." in path.parts:
            errors.append(f"figure must be a repository-relative asset: {target}")
            continue
        resolved = (digest_dir / path).resolve()
        referenced.append(resolved)
        if resolved not in registered:
            errors.append(f"figure not registered in manifest: {target}")
    if len(figures) != len(selected) or set(referenced) != registered or len(set(referenced)) != len(referenced):
        errors.append("manifest and review figures differ")
    from PIL import Image
    for path in registered:
        try:
            with Image.open(path) as img:
                img.verify()
            with Image.open(path) as img:
                img.load()
        except Exception as exc:
            errors.append(f"selected figure cannot be decoded: {path.name}: {exc}")
    return errors


def validate_evidence_source(run_dir: Path, versioned_id: str, source: dict, *, archived: bool = False) -> None:
    if not isinstance(source, dict):
        raise ValueError(f"{versioned_id}: evidence must identify its source")
    name, locator, expected = source.get("path"), source.get("locator"), source.get("sha256")
    if (not isinstance(name, str) or not name.startswith(f"papers/{versioned_id}/")
            or "\\" in name or any(part in {"", ".", ".."} for part in name.split("/"))
            or not isinstance(locator, str) or not locator.strip()):
        raise ValueError(f"{versioned_id}: evidence requires a paper-specific source and locator")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ValueError(f"{versioned_id}: invalid evidence source hash")
    if archived:
        return
    path = (run_dir / name).resolve()
    if not path.is_relative_to((run_dir / "papers" / versioned_id).resolve()) or not path.is_file():
        raise ValueError(f"{versioned_id}: evidence requires a local paper-specific source")
    if expected.lower() != hashlib.sha256(path.read_bytes()).hexdigest():
        raise ValueError(f"{versioned_id}: evidence source hash missing or mismatched")


def screening_audit(prepared_path: Path, selected_path: Path) -> list[dict]:
    prepared = load_json(prepared_path, {})
    decisions = read_screening(prepared, selected_path)
    candidates = {p["versioned_id"]: p for p in prepared["candidates"]}
    excluded = [key for key, decision in decisions.items()
                if decision["status"] == "excluded" and decision["stage"] == "abstract"]
    sample = sorted(excluded)
    return [{"paper": candidates[key], "decision": decisions[key]} for key in sample]


def read_screening(prepared: dict[str, Any], selected_path: Path, *, archived: bool = False) -> dict[str, Any]:
    payload = load_json(selected_path, {})
    decisions = payload.get("decisions", {})
    ids = {p["versioned_id"] for p in prepared.get("candidates", [])}
    if not isinstance(decisions, dict) or set(decisions) != ids:
        raise ValueError("decisions must cover every candidate exactly once; missing decisions cannot count as screened")
    accepted = set(payload.get("paper_ids", []))
    for key, item in decisions.items():
        if not isinstance(item, dict) or item.get("status") not in {"selected", "excluded", "pending"}:
            raise ValueError(f"{key}: invalid screening status")
        if item.get("stage") not in {"abstract", "fulltext"} or not str(item.get("reason", "")).strip():
            raise ValueError(f"{key}: screening stage and reason are required")
        if item["status"] == "selected" and item["stage"] != "fulltext":
            raise ValueError(f"{key}: selected paper must be reviewed in full text")
        if (item["status"] == "selected") != (key in accepted):
            raise ValueError(f"{key}: decisions and paper_ids disagree")
        if item["status"] == "pending":
            modern = tuple(int(x) for x in prepared.get("skill", {}).get("version", "0.0.0").split(".")) >= (3, 3, 0)
            retry = item.get("retry")
            if (modern and retry is None) or (retry is not None and retry not in {"automatic", "manual"}):
                raise ValueError(f"{key}: pending requires retry=automatic or manual")
        if item["status"] == "excluded":
            if item["stage"] == "abstract":
                if item.get("gate") != "off_topic":
                    raise ValueError(f"{key}: abstract exclusion is only allowed for off_topic")
            else:
                gate = item.get("gate")
                source = item.get("source", {})
                readable = item.get("read_status")
                if gate not in {"company", "online_ab"} or readable not in {"available", "partial"}:
                    raise ValueError(f"{key}: fulltext exclusion requires a readable gate source; otherwise pending")
                if readable == "partial" and gate != "company":
                    raise ValueError(f"{key}: incomplete experiment text cannot establish no online A/B")
                validate_evidence_source(selected_path.parent, key, source, archived=archived)
    return decisions
