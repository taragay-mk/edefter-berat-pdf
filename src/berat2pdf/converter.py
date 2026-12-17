"""XSLT 2.0->1.0 normalization, Playwright PDF generation, and batch orchestration."""

from __future__ import annotations

import html
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree
from playwright.sync_api import sync_playwright

from berat2pdf.parser import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    SAFE_XML_PARSER,
    BeratRecord,
    ByteBudget,
    decode_xml_bytes,
    deduplicate_gib_records,
    discover_sources,
    parse_berat_record,
    read_xml_source_bytes,
)
from berat2pdf.report import default_excel_path, sort_berat_records, write_berat_excel

XSL_NS = "http://www.w3.org/1999/XSL/Transform"
_CONTROL_CHAR_RE = re.compile(r"[\x80-\x9f]")
_TITLE_TAG_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HTML_OPEN_RE = re.compile(r"<html\b[^>]*>", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ConversionItemResult:
    """Outcome for a single discovered XML source or failed archive."""

    source_name: str
    output_path: Path | None
    success: bool
    duration_sec: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ConversionSummary:
    """Aggregate report for a conversion batch."""

    total_discovered: int
    processed: int
    succeeded: int
    failed: int
    unsigned_skipped: int
    excel_path: Path | None
    results: list[ConversionItemResult]


def _short_error(exc: Exception, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}").strip()[:limit]


def clean_html_control_chars(html_str: str) -> str:
    """Strip C1 control characters (128 <= ord(c) <= 159) from transformed HTML."""
    return _CONTROL_CHAR_RE.sub("", html_str)


def ensure_html_title(html_str: str, title: str) -> str:
    """Ensure rendered HTML has a non-empty <title> so PDF viewers do not show about:blank."""
    clean_title = title.strip() or "berat"
    title_tag = f"<title>{html.escape(clean_title, quote=False)}</title>"

    title_match = _TITLE_TAG_RE.search(html_str)
    if title_match is not None:
        existing = title_match.group(1).strip()
        if existing and existing.lower() != "about:blank":
            return html_str
        return f"{html_str[: title_match.start()]}{title_tag}{html_str[title_match.end() :]}"

    head_match = _HEAD_OPEN_RE.search(html_str)
    if head_match is not None:
        return f"{html_str[: head_match.end()]}{title_tag}{html_str[head_match.end() :]}"

    html_match = _HTML_OPEN_RE.search(html_str)
    if html_match is not None:
        return (
            f"{html_str[: html_match.end()]}<head>{title_tag}</head>{html_str[html_match.end() :]}"
        )

    return f"<head>{title_tag}</head>{html_str}"


def normalize_xslt_to_1_0(xslt_bytes: bytes) -> etree._Element:
    """Normalize GİB XSLT 2.0 stylesheets (character-map / version='2.0') for lxml XSLT 1.0."""
    root = etree.fromstring(xslt_bytes, parser=SAFE_XML_PARSER)

    for char_map in root.xpath(".//xsl:character-map", namespaces={"xsl": XSL_NS}):
        parent = char_map.getparent()
        if parent is not None:
            parent.remove(char_map)

    for output_el in root.xpath(".//xsl:output", namespaces={"xsl": XSL_NS}):
        output_el.attrib.pop("use-character-maps", None)

    if root.tag in {f"{{{XSL_NS}}}stylesheet", f"{{{XSL_NS}}}transform"}:
        root.set("version", "1.0")

    return root


def compile_xslt_bytes(xslt_bytes: bytes) -> etree.XSLT:
    """Normalize and compile an XSLT stylesheet once with network access disabled."""
    normalized_root = normalize_xslt_to_1_0(xslt_bytes)
    return etree.XSLT(
        normalized_root,
        access_control=etree.XSLTAccessControl(read_network=False),
    )


def transform_xml_with_xslt(compiled_xslt: etree.XSLT, xml_root: etree._Element) -> str:
    """Transform XML root to cleaned HTML string in memory."""
    html_str = str(compiled_xslt(xml_root))
    return clean_html_control_chars(html_str)


def resolve_xslt_bytes(
    xsl_path: Path | None,
    embedded_xslt_bytes: bytes | None,
    cwd: Path | None = None,
) -> bytes:
    """Resolve XSLT bytes from explicit --xsl, embedded ZIP berat.xslt, or cwd/berat.xslt."""
    if xsl_path is not None:
        resolved = xsl_path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"XSLT şablon dosyası bulunamadı: {resolved}")
        return resolved.read_bytes()

    if embedded_xslt_bytes is not None:
        return embedded_xslt_bytes

    cwd_xsl = (cwd or Path.cwd()) / "berat.xslt"
    if cwd_xsl.is_file():
        return cwd_xsl.read_bytes()

    raise FileNotFoundError(
        "berat.xslt bulunamadı (--xsl ile belirtin veya ZIP/çalışma dizininde bulundurun)."
    )


def resolve_unique_pdf_path(output_dir: Path, stem: str, reserved: set[Path]) -> Path:
    """Return a collision-free PDF path (`name.pdf`, `name_2.pdf`, ...) and reserve it."""
    safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip() or "berat"
    candidate = output_dir / f"{safe_stem}.pdf"
    idx = 2
    while candidate in reserved or candidate.exists():
        candidate = output_dir / f"{safe_stem}_{idx}.pdf"
        idx += 1
    reserved.add(candidate)
    return candidate


def _find_system_chromium() -> str | None:
    for candidate in ("chromium", "chromium-browser", "google-chrome", "chrome"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _launch_chromium(playwright: Any) -> Any:
    """Launch headless Chromium via Playwright, falling back to system Chromium if needed."""
    env_browser = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", "").strip()
    if env_browser and Path(env_browser).is_file():
        return playwright.chromium.launch(executable_path=env_browser, headless=True)

    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        sys_browser = _find_system_chromium()
        if sys_browser:
            return playwright.chromium.launch(executable_path=sys_browser, headless=True)
        raise


def convert_batch(
    input_path: Path,
    output_dir: Path,
    *,
    xsl_path: Path | None = None,
    excel_out: Path | None = None,
    recursive: bool = False,
    all_xml: bool = False,
    include_unsigned: bool = False,
    landscape: bool = False,
    generate_pdf: bool = True,
    generate_excel: bool = True,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    on_item_done: Callable[[int, int, ConversionItemResult], None] | None = None,
) -> ConversionSummary:
    """Discover, filter, deduplicate, and convert Berat XMLs to PDF and/or Excel."""
    if not generate_pdf and not generate_excel:
        raise ValueError("PDF ve Excel çıktılarının her ikisi birden kapatılamaz.")

    sources, embedded_xslt, discovery_errors = discover_sources(
        input_path,
        recursive=recursive,
        all_xml=all_xml,
        max_decompressed_bytes=max_decompressed_bytes,
    )

    compiled_xslt: etree.XSLT | None = None
    if generate_pdf and sources:
        xslt_bytes = resolve_xslt_bytes(xsl_path, embedded_xslt)
        compiled_xslt = compile_xslt_bytes(xslt_bytes)

    resolved_out = output_dir.expanduser().resolve()
    results: list[ConversionItemResult] = [
        ConversionItemResult(
            source_name=name,
            output_path=None,
            success=False,
            duration_sec=0.0,
            error=err,
        )
        for name, err in discovery_errors
    ]

    if not sources:
        return ConversionSummary(
            total_discovered=len(results),
            processed=len(results),
            succeeded=0,
            failed=len(results),
            unsigned_skipped=0,
            excel_path=None,
            results=results,
        )

    budget = ByteBudget(max_decompressed_bytes)
    parsed_records: list[BeratRecord] = []

    for src in sources:
        t0 = time.perf_counter()
        try:
            raw_bytes = read_xml_source_bytes(src, budget=budget)
            xml_text = decode_xml_bytes(raw_bytes)
            parsed_records.append(parse_berat_record(src, xml_text))
        except Exception as exc:
            item_res = ConversionItemResult(
                source_name=src.display_name,
                output_path=None,
                success=False,
                duration_sec=time.perf_counter() - t0,
                error=_short_error(exc),
            )
            results.append(item_res)

    unique_records, unsigned_skipped = deduplicate_gib_records(
        parsed_records, include_unsigned=include_unsigned
    )
    sorted_records = sort_berat_records(unique_records)

    if generate_pdf and sorted_records:
        assert compiled_xslt is not None
        resolved_out.mkdir(parents=True, exist_ok=True)
        reserved_paths: set[Path] = set()
        total_work = len(sorted_records)

        with sync_playwright() as playwright:
            browser = _launch_chromium(playwright)
            try:
                context = browser.new_context()
                page = context.new_page()
                page.emulate_media(media="print")

                for idx, rec in enumerate(sorted_records, 1):
                    t0 = time.perf_counter()
                    pdf_path: Path | None = None
                    try:
                        html_str = transform_xml_with_xslt(compiled_xslt, rec.xml_root)
                        pdf_path = resolve_unique_pdf_path(
                            resolved_out, rec.source.xml_stem, reserved_paths
                        )
                        html_str = ensure_html_title(html_str, pdf_path.stem)
                        page.set_content(html_str, wait_until="load", timeout=60_000)
                        page.pdf(
                            path=str(pdf_path),
                            format="A4",
                            landscape=landscape,
                            print_background=True,
                        )
                        res = ConversionItemResult(
                            source_name=rec.source.display_name,
                            output_path=pdf_path,
                            success=True,
                            duration_sec=time.perf_counter() - t0,
                        )
                    except Exception as exc:
                        if pdf_path is not None and pdf_path.exists():
                            pdf_path.unlink(missing_ok=True)
                        res = ConversionItemResult(
                            source_name=rec.source.display_name,
                            output_path=None,
                            success=False,
                            duration_sec=time.perf_counter() - t0,
                            error=_short_error(exc),
                        )
                    results.append(res)
                    if on_item_done is not None:
                        on_item_done(idx, total_work, res)
            finally:
                browser.close()
    else:
        for idx, rec in enumerate(sorted_records, 1):
            res = ConversionItemResult(
                source_name=rec.source.display_name,
                output_path=None,
                success=True,
                duration_sec=0.0,
            )
            results.append(res)
            if on_item_done is not None:
                on_item_done(idx, len(sorted_records), res)

    written_excel: Path | None = None
    if generate_excel and sorted_records:
        target_excel = excel_out if excel_out is not None else default_excel_path(resolved_out)
        written_excel = write_berat_excel(sorted_records, target_excel)

    succeeded = sum(1 for r in results if r.success)
    failed = sum(1 for r in results if not r.success)
    return ConversionSummary(
        total_discovered=len(sources) + len(discovery_errors),
        processed=len(results),
        succeeded=succeeded,
        failed=failed,
        unsigned_skipped=unsigned_skipped,
        excel_path=written_excel,
        results=results,
    )
