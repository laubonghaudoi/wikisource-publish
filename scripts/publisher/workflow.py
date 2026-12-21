"""Prepare, publish and verify workflow orchestration for Wikisource books."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable

from md_wikitext import collect_images, convert, load_markdown, source_html
from privacy_guard import PrivacyViolationError, check_outbound_mapping
from publisher.coverage import check_image_pages, prepare_coverage, recheck
from publisher.media import (
    collect_and_prepare_images,
    ensure_remote_asset,
    image_mapping,
    read_pdf_page_map,
    resolve_pdf,
)
from publisher.metadata import (
    default_edit_summary,
    description,
    extract_remote_categories,
    make_header,
    make_subpage_toc,
    missing_required_fields,
    normalize_categories,
    validate_metadata_structure,
)
from publisher.models import (
    PublicationError,
    checked_local,
    clients,
    emit,
    file_record,
    filename,
    json_write,
    now,
    publication_equal,
    save_job,
)
from publisher.validation import document_structure, layout_diagnostics, validate_body, validate_pdf_embeds


def _assert_outbound_privacy(
    job: dict,
    whole: str,
    summary: str,
    *,
    allowed_wiki_user: str | None = None,
) -> None:
    """Block any local OS username, home path, private blocklist match or forge URL before remote writes."""
    meta = job.get("metadata", {})
    fields: dict[str, str | None] = {
        "title": job.get("title"),
        "publication.wikitext": whole,
        "edit_summary": summary,
        "metadata.notes": meta.get("notes"),
        "metadata.edit_summary": meta.get("edit_summary"),
        "metadata.source": meta.get("source"),
    }
    forge_fields = {"edit_summary", "metadata.notes", "metadata.edit_summary"}
    pdf = job.get("pdf", {})
    if pdf.get("path") and pdf.get("status") != "reused" and meta.get("source"):
        fields["pdf.description"] = description(job)
        forge_fields.add("pdf.description")
    for idx, image in enumerate(job.get("images", [])):
        if image.get("source_kind") != "pdf_page":
            key = f"images[{idx}].description"
            fields[key] = description(job, image)
            forge_fields.add(key)
    try:
        check_outbound_mapping(
            fields,
            allowed_wiki_user=allowed_wiki_user,
            forge_url_fields=forge_fields,
        )
    except PrivacyViolationError as exc:
        raise PublicationError(str(exc)) from exc


@dataclass(frozen=True)
class RuntimeHooks:
    """Injectable IO and side-effect dependencies for deterministic unit testing."""

    clients_fn: Callable[..., tuple[Any, Any]] = clients
    emit_fn: Callable[..., None] = emit
    verify_fn: Callable[..., Any] | None = None


def assemble_publication(job: dict, body_wiki: str) -> str:
    """Combine header, validated body, TOC, license and categories without disabling reader conversion."""
    subpages = job["metadata"].get("subpages")
    if subpages and not body_wiki.strip():
        raise PublicationError(
            "Root page with metadata.subpages must include substantive introductory/bibliographic prose, not an empty directory."
        )
    categories = "\n".join(job.get("categories", []))
    # Per Wikisource:繁简处理, published articles must not include __NOCONTENTCONVERT__ so readers
    # can choose 不轉換 / 簡體 / 繁體; conversion is disabled only during read-only parse validation.
    parts = [make_header(job) + body_wiki.rstrip()]
    toc = make_subpage_toc(job)
    if toc:
        parts.append(toc)
    license_text = (job["metadata"].get("license_wikisource") or "").strip()
    if license_text:
        parts.append(license_text)
    if categories:
        parts.append(categories)
    return "\n\n".join(parts).rstrip("\n")


def _convert(job, body):
    converted = convert(body, image_mapping(job), title=job["title"])
    if job["metadata"].get("scroll_tables"):
        converted["wikitext"], count = re.subn(
            r'^\{\| class="wikitable[^\n]*\n.*?^\|\}$',
            lambda m: '<div style="max-width:100%; overflow-x:auto;">\n' + m[0] + '\n</div>',
            converted["wikitext"], flags=re.M | re.S)
        if count != converted["statistics"]["tables"]:
            raise PublicationError("有表格未能加上橫向捲動框。")
    for page in job.get("coverage", {}).get("supplement", []):
        pdf = job["pdf"]["filename"]
        alt = f"第{page}張原圖"
        converted["wikitext"] += f"\n[[File:{pdf}|page={page}|frameless|480px|alt={alt}|{alt}]]\n"
        converted["images"].append({"filename": pdf, "page": page, "alt": alt})
    return converted


def render_job(job: dict, work: Path) -> tuple[str, str]:
    """Convert prepared Markdown into body/full wikitext and persist package artifacts."""
    checked_local(job["markdown"]["path"], job["markdown"]["sha256"])
    _, body = load_markdown(job["markdown"]["path"])
    converted = _convert(job, body)
    body_wiki = converted["wikitext"]
    whole = assemble_publication(job, body_wiki)
    (work / "body.wikitext").write_text(body_wiki, encoding="utf-8")
    (work / "publication.wikitext").write_text(whole, encoding="utf-8")
    (work / "source-body.html").write_text(source_html(body, title=job["title"]), encoding="utf-8")
    json_write(work / "expected-tables.json", converted["expected_tables"])
    job["statistics"] = converted["statistics"]
    job["publication_sha256"] = hashlib.sha256(whole.encode("utf-8")).hexdigest()
    job["body_sha256"] = hashlib.sha256(body_wiki.encode("utf-8")).hexdigest()
    job["image_order"] = converted["images"]
    save_job(work, job)
    return whole, body_wiki


def checked_package(work: Path, job: dict) -> None:
    """Re-verify every local source file and derived build artifact before API calls."""
    report = recheck(work, job)
    check_image_pages(report, {im["target"]: im.get("original_scan_page", im["pdf_page"]) for im in job["images"]
                               if im.get("source_kind") == "pdf_page"}, job["coverage"]["inputs"]["source"]["path"])
    for im in job["images"]:
        if im.get("source_kind") == "pdf_page" and "commons_pages" in report:
            if report["commons_pages"][im["original_scan_page"]-1] != im["pdf_page"]:
                raise PublicationError("共享資源原圖頁碼同對照表唔一致。")
    for record in [job["markdown"], job["pdf"], *job["images"], job.get("pdf_page_map", {})]:
        if record.get("path"):
            checked_local(record["path"], record["sha256"])
    checked_local(work / "publication.wikitext", job["publication_sha256"])
    checked_local(work / "body.wikitext", job["body_sha256"])
    _, body = load_markdown(job["markdown"]["path"])
    if (work / "source-body.html").read_text(encoding="utf-8") != source_html(body, title=job["title"]):
        raise PublicationError("Source comparison artifact changed; prepare again.")
    if job.get("pdf_page_map"):
        pages = read_pdf_page_map(
            job["pdf_page_map"]["path"], [im["target"] for im in job["images"]], job["pdf"]
        )
        recorded = {im["target"]: im.get("original_scan_page", im["pdf_page"])
                    for im in job["images"] if im.get("source_kind") == "pdf_page"}
        if pages != recorded:
            raise PublicationError("Prepared PDF page records differ from the reviewed map.")
    fresh = _convert(job, body)
    if (
        fresh["wikitext"] != (work / "body.wikitext").read_text(encoding="utf-8")
        or fresh["expected_tables"] != json.loads((work / "expected-tables.json").read_text(encoding="utf-8"))
        or fresh["images"] != job["image_order"]
        or assemble_publication(job, fresh["wikitext"]) != (work / "publication.wikitext").read_text(encoding="utf-8")
    ):
        raise PublicationError("Conversion artifacts differ from the current source/converter; prepare again.")


def _group_jobs(work, job):
    """Require every other part to have passed preparation from the same whole book."""
    report = json.loads((work / "coverage.json").read_text(encoding="utf-8"))
    group = []
    for part in report["parts"]:
        folder = Path(part["workdir"])
        if folder == work:
            member = job
        else:
            member = json.loads((folder / "job.json").read_text(encoding="utf-8"))
            checked_package(folder, member)
        if (member["title"] != part["title"] or member["markdown"] != part["markdown"]
                or member["coverage"]["inputs"] != job["coverage"]["inputs"]
                or member["metadata"].get("publication_blockers")):
            raise PublicationError("全冊分稿、核對依據或發佈狀態唔一致。")
        group.append((folder, member))
    return group


def _assert_remote_unchanged(current: dict, expected: dict, message: str) -> None:
    if current.get("revid") != expected.get("revid") or current.get("missing") != expected.get("missing"):
        raise PublicationError(message)


def _materialize_media(job: dict, work: Path, commons, emit_fn: Callable[..., None]) -> dict:
    if job["pdf"].get("status") == "reused" or not job["pdf"].get("path"):
        pdf_info = commons.file_info(job["pdf"]["filename"])
        if not pdf_info or pdf_info["sha1"] != job["pdf"]["sha1"]:
            raise PublicationError("Commons source PDF changed since preparation.")
    else:
        pdf_info = ensure_remote_asset(
            commons, job["pdf"], job["pdf"]["filename"], description(job), job, work
        )
    job["pdf"].update(filename=pdf_info["name"], remote=pdf_info)
    save_job(work, job)

    for index, image in enumerate(job["images"], 1):
        if image.get("source_kind") == "pdf_page":
            image.update(commons_filename=pdf_info["name"], status="reused_pdf_page")
            save_job(work, job)
        else:
            requested = image.get("commons_filename", image["requested_filename"])
            ensure_remote_asset(commons, image, requested, description(job, image), job, work)
        emit_fn(
            "image_ready",
            completed=index,
            total=len(job["images"]),
            filename=image["commons_filename"],
            status=image["status"],
        )
    return pdf_info


def _verify_media_records(job: dict, commons, pdf_info: dict | None, pdf_embeds_ok: bool) -> list[dict]:
    pdf_ok = bool(pdf_info and pdf_info["sha1"] == job["pdf"]["sha1"])
    checks = []
    for record in job["images"]:
        name = record.get("commons_filename", record["requested_filename"])
        if record.get("source_kind") == "pdf_page":
            checks.append({
                "target": record["target"],
                "commons_filename": job["pdf"]["filename"],
                "source_kind": "pdf_page",
                "pdf_page": record["pdf_page"],
                "source_pdf_sha1": job["pdf"]["sha1"],
                "local_render_sha256": record["sha256"],
                "ok": pdf_ok and pdf_embeds_ok,
                "url": (pdf_info or {}).get("url"),
            })
        else:
            info = commons.file_info(name)
            ok = bool(
                info
                and info["sha1"] == record["sha1"]
                and (info["width"], info["height"]) == (record["width"], record["height"])
            )
            checks.append({
                "target": record["target"],
                "commons_filename": name,
                "ok": ok,
                "url": (info or {}).get("url"),
            })
    return checks


def audit(args, *, hooks: RuntimeHooks | None = None):
    """Check a proposed edition without authenticating, uploading or editing."""
    hooks = hooks or RuntimeHooks()
    md = Path(args.markdown).expanduser().resolve()
    meta, _ = load_markdown(md)
    metadata = json.loads(Path(args.metadata).read_text(encoding="utf-8")) if args.metadata else {}
    title = args.title or metadata.get("title") or meta.get("title") or md.stem
    work = Path(args.workdir).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    commons, _ = hooks.clients_fn()
    if getattr(args, "equivalent_pdf", None) or str(args.pdf).startswith(("File:", "http://", "https://")):
        pdf = resolve_pdf(getattr(args, "equivalent_pdf", None) or args.pdf, work, commons, title, metadata)
    else:
        pdf = file_record(args.pdf)
    proof = prepare_coverage(args, pdf, md, title, metadata, work)
    hooks.emit_fn("audited", title=title, report=proof["report"]["path"])
    return proof


def prepare(args, *, hooks: RuntimeHooks | None = None) -> dict:
    """Validate sources, resolve PDF/image plans, render wikitext and save local package."""
    hooks = hooks or RuntimeHooks()
    md = Path(args.markdown).expanduser().resolve()
    meta, body = load_markdown(md)
    overrides = json.loads(Path(args.metadata).read_text(encoding="utf-8")) if args.metadata else {}
    title = args.title or overrides.get("title") or meta.get("題名") or meta.get("title") or md.stem
    metadata = {"author": meta.get("作者", meta.get("author", "")), **overrides}
    if any(ch in title for ch in "[]{}|<>\n") or ":" in title:
        raise PublicationError("Expected a plain main-namespace book title.")
    validate_metadata_structure(title, metadata)
    missing = missing_required_fields(metadata)
    if missing:
        raise PublicationError(
            "Prepare verified metadata first (agent may derive it from PDF/Commons/author sources). Missing: "
            + ", ".join(missing)
        )

    work = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else md.parent / ".ocr_work/wikisource-publish" / filename(title)
    )
    work.mkdir(parents=True, exist_ok=True)
    old = json.loads((work / "job.json").read_text(encoding="utf-8")) if (work / "job.json").exists() else None
    commons, wiki = hooks.clients_fn()
    remote_page = wiki.page(title)
    pdf = resolve_pdf(getattr(args, "equivalent_pdf", None) or args.pdf, work, commons, title, metadata)

    coverage = prepare_coverage(args, pdf, md, title, metadata, work)
    targets = [item["target"] for item in collect_images(body, md, title=title)]
    map_path = getattr(args, "pdf_page_map", None)
    page_map = read_pdf_page_map(map_path, targets, pdf) if map_path else {}
    if page_map:
        report = json.loads((work / "coverage.json").read_text(encoding="utf-8"))
        check_image_pages(report, page_map, coverage["inputs"]["source"]["path"])
    images = collect_and_prepare_images(
        body, md, title, metadata, pdf, (old or {}).get("images", []), page_map
    )
    if "equivalent" in coverage["inputs"]:
        order = json.loads((work / "coverage.json").read_text(encoding="utf-8"))["commons_pages"]
        for image in images:
            if image.get("source_kind") == "pdf_page":
                n = image["pdf_page"]
                image.update(original_scan_page=n, pdf_page=order[n-1], scan_page=order[n-1])
            elif image.get("scan_page"):
                image["scan_page"] = order[image["scan_page"]-1]

    remote_categories = extract_remote_categories(remote_page.get("content", ""))
    configured_categories = [] if metadata.get("section") else normalize_categories(metadata.get("categories"))
    categories = list(dict.fromkeys([*remote_categories, *configured_categories]))

    job = {
        "schema_version": 2,
        "coverage": coverage,
        "status": "prepared",
        "prepared_utc": now(),
        "title": title,
        "markdown": file_record(md),
        "metadata": metadata,
        "pdf": pdf,
        "images": images,
        "base_page": {k: v for k, v in remote_page.items() if k != "content"},
        "categories": categories,
    }
    if map_path:
        job["pdf_page_map"] = file_record(map_path)
    (work / "previous-page.wikitext").write_text(remote_page.get("content", ""), encoding="utf-8")

    whole, _ = render_job(job, work)
    _assert_outbound_privacy(
        job,
        whole,
        default_edit_summary(job, remote_page.get("missing", True)),
        allowed_wiki_user=getattr(wiki, "username", None),
    )
    if not args.offline_validation:
        validate_body(job, work, wiki)
    source_structure = document_structure((work / "source-body.html").read_text(encoding="utf-8"))
    mode, wikitext_bytes, advisories = layout_diagnostics(job, whole, source_structure)
    prep = {
        "workdir": str(work),
        "title": title,
        "layout_mode": mode,
        "wikitext_bytes": wikitext_bytes,
        "images": len(images),
        "statistics": job["statistics"],
        "base_revision": remote_page.get("revid"),
        "pdf_status": pdf["status"],
        "layout_advisories": advisories,
    }
    json_write(work / "preparation.json", prep)
    hooks.emit_fn(
        "prepared",
        workdir=str(work),
        title=title,
        layout_mode=mode,
        wikitext_bytes=wikitext_bytes,
        images=len(images),
        statistics=job["statistics"],
        layout_advisories=advisories,
    )
    return prep


def publish(args, *, hooks: RuntimeHooks | None = None):
    """Upload missing media, re-validate full wikitext, publish article and trigger verify."""
    hooks = hooks or RuntimeHooks()
    work = Path(args.workdir).resolve()
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    blockers = job.get("metadata", {}).get("publication_blockers", [])
    if blockers:
        raise PublicationError("Prepared package is for review only: " + "; ".join(str(item) for item in blockers))
    checked_package(work, job)

    group = _group_jobs(work, job)
    anon_commons, anon_wiki = hooks.clients_fn()
    for folder, member in group:
        if folder != work:
            live = anon_wiki.page(member["title"])
            previous = (folder / "publication.wikitext").read_text(encoding="utf-8")
            if live.get("missing") or not publication_equal(live.get("content", ""), previous):
                _assert_remote_unchanged(live, member["base_page"], "分頁準備後有改動，請先合併。")
                if work == group[0][0]:
                    raise PublicationError("請先刊齊所有子頁，最後先提交根頁。")
                if not live.get("missing") and not args.update_existing:
                    raise PublicationError("更新既有分頁須有用戶授權。")
        if len(group) > 1:
            validate_body(member, folder, anon_wiki)
    if job["pdf"]["status"] == "reused" or not job["pdf"].get("path"):
        remote = anon_commons.file_info(job["pdf"]["filename"])
        if not remote or remote.get("sha1") != job["pdf"]["sha1"]:
            raise PublicationError("共享資源嘅原件已改動。")
    current = anon_wiki.page(job["title"])
    already_published = (work / "publication.wikitext").read_text(encoding="utf-8")
    if not current.get("missing") and publication_equal(current.get("content", ""), already_published):
        hooks.emit_fn("article_unchanged", revision=current["revid"])
        verify_fn = hooks.verify_fn or (lambda ns: verify(ns, hooks=hooks))
        return verify_fn(argparse.Namespace(workdir=str(work), credentials=None))

    _assert_remote_unchanged(current, job["base_page"], "文章已有改動，請比對後重新 prepare。")
    if not current.get("missing") and not args.update_existing:
        raise PublicationError("更新既有頁面須有用戶授權。")
    validate_body(job, work, anon_wiki)
    commons, wiki = hooks.clients_fn(args.credentials)
    _assert_outbound_privacy(
        job,
        already_published,
        default_edit_summary(job, current.get("missing", False)),
        allowed_wiki_user=getattr(wiki, "username", None),
    )
    needs_commons = (job["pdf"].get("path") and job["pdf"].get("status") != "reused") or any(
        im.get("source_kind") != "pdf_page" for im in job["images"]
    )
    if needs_commons:
        commons.login()
    wiki.login()

    current = wiki.page(job["title"])
    _assert_remote_unchanged(
        current,
        job["base_page"],
        "The target article changed after preparation; compare the current page and prepare again before updating.",
    )
    if not current.get("missing") and not args.update_existing:
        raise PublicationError(
            "Target exists. Explicit update authorization is required; use --update-existing only for an authorized update."
        )

    _materialize_media(job, work, commons, hooks.emit_fn)
    whole, _ = render_job(job, work)
    summary = default_edit_summary(job, current.get("missing", False))
    _assert_outbound_privacy(
        job,
        whole,
        summary,
        allowed_wiki_user=getattr(wiki, "username", None),
    )

    parsed = wiki.parse(whole, job["title"])
    (work / "publication-preview.html").write_text(parsed["html"], encoding="utf-8")
    if re.search(r'class="[^"]*\berror\b', parsed["html"]):
        raise PublicationError(
            "Full-page preview contains parser/template errors. Inspect publication-preview.html before publishing."
        )
    if not validate_pdf_embeds(parsed["html"], job):
        raise PublicationError("PDF page previews are missing or out of order. No article was published.")

    sizeinfo = wiki.request({"action": "query", "meta": "siteinfo", "siprop": "general"})
    limit = sizeinfo["query"]["general"]["maxarticlesize"]
    if len(whole.encode("utf-8")) > limit:
        raise PublicationError(
            f"Book exceeds this wiki's single-page limit ({limit} bytes). No split or partial article was published."
        )

    checked_package(work, job)
    final_page = wiki.page(job["title"])
    _assert_remote_unchanged(
        final_page,
        current,
        "Article changed while assets were uploaded; assets were saved, but no article update was attempted.",
    )
    result = wiki.edit(
        job["title"],
        whole,
        summary,
        base_revision=current.get("revid"),
        base_timestamp=current.get("timestamp"),
        create_only=current.get("missing", False),
    )
    job.update(status="published", published=result, published_utc=now())
    save_job(work, job)
    hooks.emit_fn("published", **result)
    verify_fn = hooks.verify_fn or (lambda ns: verify(ns, hooks=hooks))
    return verify_fn(argparse.Namespace(workdir=str(work), credentials=None))


def verify(args, *, hooks: RuntimeHooks | None = None) -> dict:
    """Re-read the live article and verify wikitext, tables, PDF and all images via API."""
    hooks = hooks or RuntimeHooks()
    work = Path(args.workdir).resolve()
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    checked_package(work, job)

    group = _group_jobs(work, job)
    commons, wiki = hooks.clients_fn()
    if group[0][0] == work:
        for folder, member in group[1:]:
            verify(argparse.Namespace(workdir=str(folder)), hooks=hooks)
    current = wiki.page(job["title"])
    expected = (work / "publication.wikitext").read_text(encoding="utf-8")
    if current.get("missing") or not publication_equal(current.get("content", ""), expected):
        raise PublicationError(
            "Live article is missing or differs from the prepared publication. Verification did not pass."
        )

    conversion = validate_body(job, work, wiki)
    pdf_info = commons.file_info(job["pdf"]["filename"])
    pdf_ok = bool(pdf_info and pdf_info["sha1"] == job["pdf"]["sha1"])
    parsed = wiki.parse(expected, job["title"])
    pdf_embeds_ok = validate_pdf_embeds(parsed["html"], job)
    image_checks = _verify_media_records(job, commons, pdf_info, pdf_embeds_ok)
    # Facsimiles can be the only images. They have no standalone upload records.
    images_ok = pdf_embeds_ok and all(item["ok"] for item in image_checks)

    (work / "published-page.html").write_text(parsed["html"], encoding="utf-8")
    report = {
        "checked_utc": now(),
        "page_url": current["url"],
        "revision": current["revid"],
        "wikitext_matches": True,
        "coverage": job["coverage"]["report"]["sha256"],
        "whole_book_api": group[0][0] == work and pdf_ok and images_ok,
        "conversion": conversion,
        "pdf_ok": pdf_ok,
        "pdf_page_embeds_ok": pdf_embeds_ok,
        "pdf_url": (pdf_info or {}).get("description_url"),
        "images": image_checks,
        "all_images_ok": images_ok,
        "statistics": job["statistics"],
        "browser_visual_qa": "pending; inspect the live page in a browser",
    }
    json_write(work / "verification.json", report)
    if not report["all_images_ok"] or not pdf_ok:
        raise PublicationError("Some published media failed hash/dimension verification; see verification.json.")

    job["verified_revision"] = current["revid"]
    job["status"] = "published_api_verified"
    save_job(work, job)
    hooks.emit_fn(
        "api_verified",
        page_url=current["url"],
        revision=current["revid"],
        image_count=len(image_checks),
        pdf_url=report["pdf_url"],
    )
    return report
