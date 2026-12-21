"""Independent collation of one physical PDF, a reviewed transcript and all publication parts."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess

import yaml

from md_wikitext import SCAN_MARKER_RE, collect_images, load_markdown, strip_scan_markers
from publisher.metadata import validate_subpages
from publisher.models import PublicationError, checked_local, digest, file_record, first_difference, json_write

KINDS = {"text", "image", "mixed", "blank", "nonbook", "missing"}
PICTURE = re.compile(r"!\[[^\]]*]\([^\n]+?\)|<img\b[^>]*>", re.I)
HEADING = re.compile(r"^#{1,6}[ \t]+(.+)$", re.M)
SELECTION_NOTICE = re.compile(
    r"(?:本頁|本次|這次|今次|此處|此次|本站)(?:僅|只|淨係|選擇)(?:收|錄|刊|登|發佈|轉錄|摘)"
    r"|(?:本頁|本次|這次|今次|此處|此次|本站)(?:選刊|選錄|節錄|摘錄)"
    r"|(?:卷首|書前|書末|卷末)[^。！？\n]{0,80}(?:未收|未錄|未刊|從略|略去)(?:[。！？\n]|$)"
    r"|(?:^|[，。])錄(?:漢|中|英|日|俄|蒙)文部分(?:[。！\n]|$)"
)


def page_count(path):
    """Count physical pages, never deriving the expected count from Markdown."""
    with open(path, "rb") as stream:
        head = stream.read(1024).lstrip()
    if head.startswith(b"version https://git-lfs.github.com/spec/"):
        raise PublicationError("原件仲係 Git LFS 指標，請先取原件。")
    if not head.startswith(b"%PDF-"):
        raise PublicationError("底本唔係 PDF。")
    try:
        result = subprocess.run(["pdfinfo", str(path)], capture_output=True, timeout=90,
                                env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublicationError("未能執行 Poppler pdfinfo 核對原件頁數。") from exc
    m = re.search(rb"^Pages:\s+([1-9]\d*)\s*$", result.stdout, re.M)
    if result.returncode or not m:
        raise PublicationError("讀唔到 PDF 實際頁數。")
    return int(m[1])


def _catalogue(path, source, pdf, total, problems):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if path.resolve() != source.parent / "記錄.yaml" or data.get("id") != path.parent.name:
        raise PublicationError("館藏記錄位置或登錄號同底稿唔相符。")
    entries = [t for t in data["texts"] if t.get("primary")]
    if len(entries) != 1 or (path.parent / entries[0]["file"]).resolve() != source:
        raise PublicationError("底稿同館藏主正文唔一致。")
    primary = entries[0]
    if primary.get("level") not in {"proofread", "reviewed"}:
        problems.append("館藏正文仍係機校或未校完嘅稿。")
    if primary.get("coverage") or primary.get("scan_gaps"):
        problems.append("館藏主稿仍屬選錄或有未核實頁界。")
    items = [i for i in data["items"] if i.get("sha256") == pdf["sha256"]]
    if not items and len(data["items"]) == 1 and data["items"][0].get("kind") == "online":
        if not data["items"][0].get("sha256"):
            items = data["items"]
    if primary.get("from") != pdf["sha256"] or len(items) != 1 or items[0].get("pages") != total:
        problems.append("館藏登錄嘅來源雜湊或頁數同 PDF 唔相符。")
    return items[0].get("missing_pages") if len(items) == 1 else None


def _segments(body, total, problems):
    matches = list(SCAN_MARKER_RE.finditer(body))
    if (len(re.findall(r"<!--\s*scan\b", body, re.I)) != len(matches)
            or [m[1] for m in matches] != [str(i) for i in range(1, total + 1)]):
        problems.append(f"原稿頁標必須由 1 順排至 {total}，唔可以有缺漏、重複、倒序或未定頁。")
    if matches and body[:matches[0].start()].strip():
        problems.append("原稿第一個頁標之前有內容，請核對原書同編者說明。")
    return {int(m[1]): body[m.end():matches[i+1].start() if i+1 < len(matches) else None]
            for i, m in enumerate(matches) if m[1].isdigit()}


def _body(path):
    front, raw = load_markdown(path)
    if any(front.get(k) for k in ("coverage", "scan_gaps", "partial_pages")) or (
            front.get("level") in {"unchecked", "machine", "partial", "unreviewed", "draft"}):
        raise PublicationError("底稿或發佈稿標明只收部分內容或有未定頁界。")
    return front, raw


def reading_body(segments, review):
    """Reassemble a verified tête-bêche edition. Never rewrite a printed character."""
    order = review["reading_order"]
    reason = review.get("reading_order_evidence")
    joins = review.get("reading_order_joins", {})
    if (not isinstance(order, list) or any(type(n) is not int for n in order)
            or sorted(order) != sorted(segments) or not isinstance(reason, str) or not reason.strip()):
        raise PublicationError("倒裝本要有逐頁閱讀次序同核對依據，所有實頁各列一次。")
    if not isinstance(joins, dict) or not set(joins) <= {str(n) for n in order[1:]}:
        raise PublicationError("倒裝本接頁資料有誤。")
    result = []
    for n in order:
        chunk = segments[n]
        if str(n) in joins:
            sep = joins[str(n)]
            if sep not in ("", " ") or not chunk.startswith("\n\n") or not chunk.strip():
                raise PublicationError(f"第 {n} 張只可將段首兩個換行改為接字或空格。")
            chunk = sep + chunk[2:]
        result.append(f"<!-- scan {n} -->" + chunk)
    return "".join(result)


def _join(parts):
    # Split at complete Markdown block boundaries only. Interior whitespace stays intact.
    return "\n\n".join(strip_scan_markers(text).strip("\r\n") for text in parts).strip("\r\n")


def _images(body, path):
    return [(im["target"], digest(im["path"])) for im in collect_images(body, path, title=None)]


def _parts(review, review_dir, md, title, metadata, work):
    parts = review.get("parts")
    if not parts:
        if metadata.get("subpages") or metadata.get("section"):
            raise PublicationError("分頁發佈必須共用一份有齊根頁同所有子頁嘅全冊清單。")
        return [(title, md, work)]
    group = [(p["title"], (review_dir / p["markdown"]).resolve(),
              (review_dir / p["workdir"]).resolve()) for p in parts]
    if (len(group) < 2 or any(len({g[i] for g in group}) != len(group) for i in range(3))
            or (title, md, work) not in group):
        raise PublicationError("分頁清單缺頁、重複，或者同今次嘅頁名、正文、工作目錄唔相符。")
    root = group[0][0]
    if title == root:
        pages = validate_subpages(metadata.get("subpages"), root)
        names = [root + p["page"] if p["page"].startswith("/") else p["page"] for p in pages]
        if names != [g[0] for g in group[1:]]:
            raise PublicationError("根頁目錄同全冊清單嘅子頁或順序唔相符。")
    elif not metadata.get("section") or metadata.get("parent_title", title.rsplit("/", 1)[0]) != root:
        raise PublicationError("子頁所屬同全冊清單唔相符。")
    return group


def _compare(source, body, segments, group, problems):
    texts = []
    images = []
    for title, part, _ in group:
        _, raw = _body(part)
        if not strip_scan_markers(raw).strip():
            problems.append(f"發佈稿冇實質內容（{title}）。")
        texts.append(raw)
        images.extend(_images(raw, part))
    expected = _join([body])
    actual = _join(texts)
    if expected != actual:
        diff = first_difference(expected, actual)
        problems.append(f"發佈稿同完整底稿唔相符，首處差異喺第 {diff['offset']+1} 字。"
                        f"底稿「{diff['expected']}」，發佈稿「{diff['actual']}」。")
        for n, chunk in segments.items():
            sample = chunk.strip()
            if sample and sample not in actual:
                problems.append(f"第 {n} 頁內容缺漏或改動「{sample[:65]}」。")
    if _images(body, source) != images:
        problems.append("全冊圖片嘅路徑、原檔雜湊、次序或出現次數唔相符。")
    supplied = [m[1] for raw in texts for m in SCAN_MARKER_RE.finditer(raw)]
    if supplied and supplied != [m[1] for m in SCAN_MARKER_RE.finditer(body)]:
        problems.append("發佈分稿嘅頁標同底稿唔相符。")
    return texts


def _review_pages(pages, total, segments, problems):
    if not isinstance(pages, dict) or set(pages) != {str(n) for n in range(1, total + 1)}:
        problems.append(f"逐頁核對記錄未能對應 PDF 全部 {total} 頁。")
    result = []
    for n in range(1, total+1):
        item = pages.get(str(n), {}) if isinstance(pages, dict) else {}
        kind = item.get("kind")
        evidence = item.get("evidence")
        chunk = segments.get(n, "")
        images = PICTURE.findall(chunk)
        text = PICTURE.sub("", chunk).strip()
        if kind not in KINDS or not isinstance(evidence, str) or not evidence.strip():
            problems.append(f"第 {n} 頁未有核對類別或實據。")
        elif ((kind in {"blank", "nonbook"} and chunk.strip())
              or (kind in {"text", "mixed"} and not text)
              or (kind == "image" and text)
              or (kind in {"mixed", "image"} and not images)
              or (kind == "text" and images)):
            problems.append(f"第 {n} 頁嘅正文或圖片同核對類別 {kind} 唔相符。")
        if kind == "missing" and not chunk.strip():
            problems.append(f"第 {n} 頁未註明底本缺頁。")
        if "facsimile" in item and not isinstance(item["facsimile"], bool):
            problems.append(f"第 {n} 頁補圖標記格式有誤。")
        if re.search(r"□|〔(?:不清字?|殘字|缺字|字跡不清)〕|【(?:一字未辨|缺字)】", text) and not (images or item.get("facsimile")):
            problems.append(f"第 {n} 頁有缺字，請附上對應原圖。")
        result.append(dict(scan=n, kind=kind, evidence=evidence, facsimile=bool(item.get("facsimile")),
                           sha256=hashlib.sha256(chunk.encode()).hexdigest(), characters=len(text),
                           headings=HEADING.findall(chunk), images=images))
    return result


def _inspect(inputs, pdf, md, title, metadata, work, report):
    problems = report["problems"]
    source = Path(inputs["source"]["path"])
    reviewed = Path(inputs["review"]["path"])
    review = json.loads(reviewed.read_text(encoding="utf-8"))
    if not review.get("parts") and SELECTION_NOTICE.search(metadata.get("notes") or ""):
        problems.append("頁首仍然聲明選刊或省略前後材料，請核實收錄範圍同版本說明。")
    local = inputs["original"]
    online = inputs.get("equivalent", local)
    if online["sha1"] != pdf["sha1"] or online["sha1"] != digest(online["path"], "sha1"):
        problems.append("已核對嘅原件同發佈用 PDF 唔相同。")
    if review.get("pdf_sha256") != local["sha256"] or review.get("markdown_sha256") != inputs["source"]["sha256"]:
        problems.append("原件或完整底稿已經改動，請重新逐頁核對。")
    total = page_count(local["path"])
    report.update(pdf_pages=total, pdf_sha256=local["sha256"], markdown_sha256=inputs["source"]["sha256"])
    if "equivalent" in inputs:
        from publisher.equivalent import compare_scans
        if pdf.get("status") != "reused" or page_count(online["path"]) != total:
            raise PublicationError("同圖異檔只可重用共享資源現存、實頁數相同嘅原件。")
        order = review.get("commons_pages")
        cover_proof = review.get("back_cover_evidence")
        if cover_proof is not None:
            last = review["pages"][str(total)]
            if (not isinstance(cover_proof, str) or not cover_proof.strip()
                    or last.get("kind") not in ("blank", "nonbook") or not last.get("facsimile")):
                raise PublicationError("封底移位要核實末張冇正文、交代依據同附圖。")
            report["back_cover_evidence"] = cover_proof
        report["page_pixels"] = compare_scans(local, online, order, total, back_cover=bool(cover_proof))
        report["commons_pages"] = order
        report["commons_sha256"] = online["sha256"]
        if order[0] != 1 or metadata.get("cover_pdf_page", 1) != 1:
            raise PublicationError("同圖異檔須先核實兩份封面均為首張。")
    elif "commons_pages" in review:
        raise PublicationError("另有共享資源頁序，要指定 --equivalent-pdf。")
    if "cover_pdf_page" in metadata:
        cover = metadata["cover_pdf_page"]
        if type(cover) is not int or not 1 <= cover <= total:
            problems.append("封面頁次超出原件。")
    remote_count = (pdf.get("remote") or {}).get("pagecount")
    if remote_count and remote_count != total:
        problems.append("共享資源檔案頁數同底本唔符。")
    if not inputs.get("record") and (source.parent / "記錄.yaml").is_file():
        problems.append("底稿所屬館藏記錄未核對。")
    missing = None
    if inputs.get("record"):
        missing = _catalogue(Path(inputs["record"]["path"]), source, local, total, problems)
        if missing:
            report["missing_in_source"] = missing
    declared = review.get("missing_in_source")
    has_missing = any(row.get("kind") == "missing" for row in review["pages"].values())
    if missing or declared or has_missing:
        notes = metadata.get("notes", "")
        numbers = set(re.findall(r"\d+", str(missing or "")))
        if (not isinstance(declared, str) or not declared.strip()
                or not re.search("缺|未見|佚|殘|闕|不存", notes)
                or not all(numbers <= set(re.findall(r"\d+", value)) for value in (notes, declared))):
            problems.append("殘本須喺核對記錄同頁首註明原書實缺範圍。")
    front, body = _body(source)
    if (front.get("source_sha256", local["sha256"]) != local["sha256"]
            or front.get("source_scan_pages", total) != total):
        problems.append("底稿檔頭同 PDF 雜湊或實際頁數唔符。")
    segments = _segments(body, total, problems)
    if "reading_order" in review:
        body = reading_body(segments, review)
        report["reading_order"] = review["reading_order"]
        report["reading_order_evidence"] = review["reading_order_evidence"]
        report["reading_order_joins"] = review.get("reading_order_joins", {})
    elif "reading_order_joins" in review:
        problems.append("有接頁資料，未有核實閱讀次序。")
    group = _parts(review, reviewed.parent, md, title, metadata, work)
    texts = _compare(source, body, segments, group, problems)
    report["pages"] = _review_pages(review.get("pages"), total, segments, problems)
    check_image_pages(report, metadata.get("image_scan_pages", {}), source)
    # Each part is bound to the common evidence, including the other parts' contents.
    report["parts"] = [dict(title=name, markdown=file_record(path), workdir=str(folder))
                       for name, path, folder in group]
    ends = []
    for part in texts:
        ends.append((ends[-1] if ends else 0) + len(_join([part])) + 2)
    # Markers on dedicated lines contribute no visible newline. Map ranges using
    # offsets in the exact same joined representation used above.
    marked = re.sub(r"(?m)^[ \t]*((?:<!-- scan [1-9][0-9]* -->)+)[ \t]*\r?\n", r"\1", body)
    boundary = []
    consumed = 0
    for mark in SCAN_MARKER_RE.finditer(marked):
        boundary.append(mark.start() - consumed)
        consumed += len(mark[0])
    clean = strip_scan_markers(body)
    left = len(clean) - len(clean.lstrip("\r\n"))
    bounds = [max(0, num - left) for num in boundary] + [len(_join([body]))]
    order = report.get("reading_order", range(1, total+1))
    for index, scan in enumerate(order):
        row = report["pages"][scan-1]
        if index + 1 >= len(bounds):
            row["targets"] = [group[-1][0]]
            continue
        offset, end = bounds[index:index+2]
        row["targets"] = [g[0] for g, start, stop in zip(group, [0] + ends, ends)
                          if start <= max(offset, end - 1) and stop > offset]
        if not row["targets"]:
            row["targets"] = [group[-1][0]]
    report["supplement"] = [p["scan"] for p in (report["pages"][n-1] for n in order)
                            if p["facsimile"] and p["targets"][0] == title]
    if "commons_pages" in report:
        report["supplement"] = [report["commons_pages"][n-1] for n in report["supplement"]]
        for row in report["pages"]:
            row["commons_page"] = report["commons_pages"][row["scan"]-1]


def check_image_pages(report, mapping, source):
    """Bind each explicitly mapped illustration to its page in the independent transcript."""
    if not isinstance(mapping, dict):
        raise PublicationError("圖片頁號對照表格式有誤。")
    for target, n in mapping.items():
        if type(n) is not int or not 1 <= n <= report["pdf_pages"]:
            raise PublicationError(f"圖片 {target} 嘅頁號超出原件。")
        refs = report["pages"][n-1]["images"]
        if not any(im["target"] == target for ref in refs
                   for im in collect_images(ref, source, title=None)):
            raise PublicationError(f"圖片 {target} 唔喺底稿第 {n} 張。")


def inspect(inputs, pdf, md, title, metadata, work):
    report = {"problems": [], "pages": [], "parts": []}
    try:
        for key, f in inputs.items():
            # Publication receipts and notes can change. Re-read the catalogue and
            # validate its primary, source, extent and gaps in _catalogue every time.
            if key != "record":
                checked_local(f["path"], f["sha256"])
        _inspect(inputs, pdf, Path(md).resolve(), title, metadata, work, report)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError, yaml.YAMLError, PublicationError) as exc:
        report["problems"].append(str(exc))
    report["ok"] = not report["problems"]
    return report


def library_source(args):
    """Only run the library helper from an explicitly selected trusted checkout."""
    record = getattr(args, "record", None)
    library = getattr(args, "library", None)
    if not record and not library:
        return None
    if not library or not isinstance(record, str) or not re.fullmatch("MH[0-9]{4,}", record):
        raise PublicationError("請一併指定 --library 同 --record MHxxxx。")
    location = Path(library).expanduser().resolve() / "工具" / "共用.py"
    spec = importlib.util.spec_from_file_location("manhin_catalogue", location)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    folder = helper.record_dir(record)
    data = helper.load(record)
    texts = [t for t in data["texts"] if t.get("primary")]
    if data.get("id") != record or len(texts) != 1:
        raise PublicationError("搵唔到唯一館藏主稿。")
    source = (folder / texts[0]["file"]).resolve()
    if source.parent != folder.resolve():
        raise PublicationError("主稿唔喺登錄號資料夾。")
    return source


def prepare_coverage(args, pdf, md, title, metadata, work):
    review = getattr(args, "review", None)
    equivalent = getattr(args, "equivalent_pdf", None)
    original = getattr(args, "source_pdf", None) or (args.pdf if equivalent else pdf.get("path"))
    source = Path(getattr(args, "source_markdown", None) or md).resolve()
    try:
        primary = library_source(args)
        if primary:
            if getattr(args, "source_markdown", None) and primary != source:
                raise PublicationError("指定底稿同登錄號嘅主稿唔相符。")
            source = primary
        if not review or not original:
            raise PublicationError("請提供逐頁核對記錄 --review，共享資源原件另附 --source-pdf。")
        inputs = {"review": file_record(review), "source": file_record(source),
                  "original": file_record(original)}
        if equivalent:
            inputs["equivalent"] = file_record(equivalent)
        for folder in dict.fromkeys([source.parent, Path(original).resolve().parent, md.parent]):
            catalog = folder / "記錄.yaml"
            if catalog.is_file():
                if inputs.get("record") and inputs["record"]["path"] != str(catalog):
                    raise PublicationError("底稿同發佈稿屬於唔同館藏。")
                inputs["record"] = {"path": str(catalog)}
        report = inspect(inputs, pdf, md, title, metadata, work)
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError, PublicationError) as exc:
        report = {"ok": False, "problems": [str(exc)], "pages": [], "parts": []}
    json_write(work / "coverage.json", report)
    lines = ["# 全冊核對結果", "", f"PDF 共 {report.get('pdf_pages', '未核實')} 頁。", ""]
    lines.extend("- " + x for x in report["problems"])
    if report["ok"]:
        lines.append("全冊底稿、逐頁核對記錄同發佈內容相符。仍須驗證網上版本。")
        lines.extend(["", "## 逐張核對", ""])
        for row in report["pages"]:
            link = "，附原圖" if row["facsimile"] else ""
            lines.append(f'- 第 {row["scan"]} 張（{row["kind"]}{link}）→ '
                         f'{"、".join(row["targets"])}　{row["evidence"]}')
    (work / "coverage.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not report["ok"]:
        raise PublicationError("全冊核對未通過，詳見 coverage.md。" + report["problems"][0])
    return {"inputs": inputs, "report": file_record(work / "coverage.json"),
            "supplement": report["supplement"]}


def recheck(work, job):
    proof = job.get("coverage")
    if job.get("schema_version") != 2 or not proof:
        raise PublicationError("舊版或未核對全冊嘅工作檔，只供查閱。請重新 prepare。")
    checked_local(work / "coverage.json", proof["report"]["sha256"])
    report = inspect(proof["inputs"], job["pdf"], job["markdown"]["path"], job["title"], job["metadata"], work)
    if (not report["ok"] or report != json.loads((work / "coverage.json").read_text(encoding="utf-8"))
            or report["supplement"] != proof["supplement"]):
        raise PublicationError("全冊核對記錄或底稿已變，請重新 prepare。")
    return report
