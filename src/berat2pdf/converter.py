"""Core XML/ZIP discovery, SaxonC XSLT transformation, and Playwright PDF rendering."""

from __future__ import annotations

import io
import os
import re
import shutil
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright
from saxonche import PySaxonProcessor

ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9")
DEFAULT_MAX_DECOMPRESSED_BYTES: int = 250 * 1024 * 1024  # 250 MB zip-bomb limit
MAX_ZIP_DEPTH: int = 4
_CHUNK_SIZE: int = 64 * 1024


class ZipBombError(ValueError):
    """Raised when archive decompression exceeds the configured safety byte limit."""


class XmlDecodeError(ValueError):
    """Raised when XML bytes cannot be decoded with any supported Turkish/UTF-8 encoding."""


@dataclass(frozen=True, slots=True)
class XmlSource:
    """Represents a single XML input from disk, a ZIP archive, or a nested ZIP archive."""

    source_path: Path
    arc_chain: tuple[str, ...] = ()

    @property
    def display_name(self) -> str:
        if not self.arc_chain:
            return self.source_path.name
        return f"{self.source_path.name}::{'::'.join(self.arc_chain)}"

    @property
    def xml_stem(self) -> str:
        if not self.arc_chain:
            return self.source_path.stem
        return Path(self.arc_chain[-1].replace("\\", "/")).stem


@dataclass(frozen=True, slots=True)
class ConversionItemResult:
    """Outcome for a single discovered XML source or broken archive."""

    source_name: str
    output_path: Path | None
    success: bool
    duration_sec: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ConversionSummary:
    """Aggregate report for a conversion batch."""

    total: int
    succeeded: int
    failed: int
    results: list[ConversionItemResult]


class _ByteBudget:
    """Tracks cumulative decompressed bytes across nested ZIP reads."""

    def __init__(self, limit_bytes: int) -> None:
        self.limit_bytes = limit_bytes
        self.used_bytes = 0

    def consume(self, amount: int) -> None:
        self.used_bytes += amount
        if self.used_bytes > self.limit_bytes:
            limit_mb = self.limit_bytes / (1024 * 1024)
            raise ZipBombError(
                f"Zip-bomb güvenlik sınırı aşıldı (>{limit_mb:.0f} MB toplam açılmış boyut)."
            )

    @property
    def remaining(self) -> int:
        return max(0, self.limit_bytes - self.used_bytes)


def _short_error(exc: Exception, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}").strip()[:limit]


def _is_ignored_name(name: str) -> bool:
    norm = name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    return "__MACOSX" in parts or (bool(parts) and parts[-1].startswith("._"))


def _read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, budget: _ByteBudget) -> bytes:
    """Read a ZIP member into memory while enforcing header and streaming byte limits."""
    info = zf.getinfo(member_name)
    if info.file_size > budget.remaining:
        limit_mb = budget.limit_bytes / (1024 * 1024)
        raise ZipBombError(
            f"Zip-bomb güvenlik sınırı aşıldı "
            f"({member_name}: {info.file_size} B > {limit_mb:.0f} MB)."
        )

    chunks: list[bytes] = []
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(_CHUNK_SIZE)
            if not chunk:
                break
            budget.consume(len(chunk))
            chunks.append(chunk)
    return b"".join(chunks)


def decode_xml_bytes(raw_bytes: bytes) -> str:
    """Decode XML bytes trying UTF-8 BOM, UTF-8, cp1254, and iso-8859-9 sequentially."""
    for enc in ENCODINGS:
        try:
            return raw_bytes.decode(enc, errors="strict")
        except UnicodeDecodeError:
            continue
    raise XmlDecodeError(f"XML kodlaması çözülemedi (denenenler: {', '.join(ENCODINGS)}).")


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


def _walk_zip_for_xmls(
    zf: zipfile.ZipFile,
    root_zip: Path,
    prefix_chain: tuple[str, ...],
    depth: int,
    budget: _ByteBudget,
    sources: list[XmlSource],
) -> None:
    if depth > MAX_ZIP_DEPTH:
        raise ZipBombError(f"İç içe ZIP derinlik sınırı aşıldı (>{MAX_ZIP_DEPTH}).")

    for name in sorted(zf.namelist()):
        if name.endswith("/") or _is_ignored_name(name):
            continue
        lower = name.lower()
        chain = (*prefix_chain, name)
        if lower.endswith(".xml"):
            sources.append(XmlSource(source_path=root_zip, arc_chain=chain))
        elif lower.endswith(".zip"):
            nested_bytes = _read_zip_member_bounded(zf, name, budget)
            with zipfile.ZipFile(io.BytesIO(nested_bytes), "r") as nested_zf:
                _walk_zip_for_xmls(nested_zf, root_zip, chain, depth + 1, budget, sources)


def discover_xml_sources(
    input_path: Path,
    *,
    recursive: bool = False,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[list[XmlSource], list[ConversionItemResult]]:
    """Discover standalone and (nested) ZIP-contained XMLs without writing to disk."""
    target = input_path.expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Girdi yolu bulunamadı: {target}")

    sources: list[XmlSource] = []
    errors: list[ConversionItemResult] = []
    budget = _ByteBudget(max_decompressed_bytes)

    if target.is_file():
        candidates = [target]
    else:
        iterator = target.rglob("*") if recursive else target.iterdir()
        candidates = sorted(p for p in iterator if p.is_file() and not _is_ignored_name(p.name))

    for path in candidates:
        suffix = path.suffix.lower()
        if suffix == ".xml":
            sources.append(XmlSource(source_path=path))
        elif suffix == ".zip":
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    _walk_zip_for_xmls(zf, path, (), 1, budget, sources)
            except Exception as exc:
                errors.append(
                    ConversionItemResult(
                        source_name=path.name,
                        output_path=None,
                        success=False,
                        duration_sec=0.0,
                        error=_short_error(exc),
                    )
                )

    return sources, errors


def read_xml_source_bytes(
    source: XmlSource,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    budget: _ByteBudget | None = None,
) -> bytes:
    """Read XML bytes directly from disk or traverse nested ZIPs in memory with byte limit."""
    if not source.arc_chain:
        return source.source_path.read_bytes()

    active_budget = budget if budget is not None else _ByteBudget(max_bytes)
    with zipfile.ZipFile(source.source_path, "r") as root_zf:
        current_zf = root_zf
        stack: list[zipfile.ZipFile] = []
        try:
            for member in source.arc_chain[:-1]:
                nested_bytes = _read_zip_member_bounded(current_zf, member, active_budget)
                nested_zf = zipfile.ZipFile(io.BytesIO(nested_bytes), "r")
                stack.append(nested_zf)
                current_zf = nested_zf
            return _read_zip_member_bounded(current_zf, source.arc_chain[-1], active_budget)
        finally:
            for zf in reversed(stack):
                zf.close()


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


def _compile_stylesheet(saxon_proc: Any, xsl_path: Path) -> Any:
    xslt_proc = saxon_proc.new_xslt30_processor()
    executable = xslt_proc.compile_stylesheet(stylesheet_file=str(xsl_path.resolve()))
    if executable is None or getattr(xslt_proc, "exception_occurred", False):
        msg = getattr(xslt_proc, "error_message", "") or "XSLT derleme hatası."
        raise RuntimeError(f"XSLT derlenemedi ({xsl_path}): {msg}")
    return executable


def _transform_xml_to_html(saxon_proc: Any, executable: Any, xml_text: str) -> str:
    xdm_node = saxon_proc.parse_xml(xml_text=xml_text)
    if xdm_node is None or getattr(saxon_proc, "exception_occurred", False):
        msg = getattr(saxon_proc, "error_message", "") or "XML ayrıştırılamadı."
        raise ValueError(msg)
    html_str = executable.transform_to_string(xdm_node=xdm_node)
    if html_str is None or getattr(executable, "exception_occurred", False):
        msg = getattr(executable, "error_message", "") or "XSLT dönüşümü başarısız."
        raise RuntimeError(msg)
    return str(html_str)


def convert_batch(
    input_path: Path,
    xsl_path: Path,
    output_dir: Path,
    *,
    recursive: bool = False,
    landscape: bool = False,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    on_item_done: Callable[[int, int, ConversionItemResult], None] | None = None,
) -> ConversionSummary:
    """Convert all discovered XMLs using one SaxonC compiled stylesheet and one browser session."""
    resolved_xsl = xsl_path.expanduser().resolve()
    if not resolved_xsl.is_file():
        raise FileNotFoundError(f"XSLT şablon dosyası bulunamadı: {resolved_xsl}")

    sources, discovery_errors = discover_xml_sources(
        input_path,
        recursive=recursive,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    resolved_out = output_dir.expanduser().resolve()
    results: list[ConversionItemResult] = list(discovery_errors)

    if not sources:
        total = len(results)
        failed = sum(1 for r in results if not r.success)
        return ConversionSummary(
            total=total, succeeded=total - failed, failed=failed, results=results
        )

    resolved_out.mkdir(parents=True, exist_ok=True)
    reserved_paths: set[Path] = set()
    budget = _ByteBudget(max_decompressed_bytes)
    total_work = len(sources)

    with PySaxonProcessor(license=False) as saxon_proc, sync_playwright() as playwright:
        executable = _compile_stylesheet(saxon_proc, resolved_xsl)
        browser = _launch_chromium(playwright)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.emulate_media(media="print")

            for idx, src in enumerate(sources, 1):
                t0 = time.perf_counter()
                pdf_path: Path | None = None
                try:
                    raw_bytes = read_xml_source_bytes(src, budget=budget)
                    xml_text = decode_xml_bytes(raw_bytes)
                    html_str = _transform_xml_to_html(saxon_proc, executable, xml_text)
                    pdf_path = resolve_unique_pdf_path(resolved_out, src.xml_stem, reserved_paths)
                    page.set_content(html_str, wait_until="load", timeout=60_000)
                    page.pdf(
                        path=str(pdf_path),
                        format="A4",
                        landscape=landscape,
                        print_background=True,
                    )
                    res = ConversionItemResult(
                        source_name=src.display_name,
                        output_path=pdf_path,
                        success=True,
                        duration_sec=time.perf_counter() - t0,
                    )
                except Exception as exc:
                    if pdf_path is not None and pdf_path.exists():
                        pdf_path.unlink(missing_ok=True)
                    res = ConversionItemResult(
                        source_name=src.display_name,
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

    succeeded = sum(1 for r in results if r.success)
    failed = len(results) - succeeded
    return ConversionSummary(
        total=len(results), succeeded=succeeded, failed=failed, results=results
    )
