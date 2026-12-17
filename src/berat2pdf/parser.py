"""In-memory XML/ZIP discovery, Turkish encoding recovery, and GİB Berat XPath parsing."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9")
DEFAULT_MAX_DECOMPRESSED_BYTES: int = 250 * 1024 * 1024  # 250 MB zip-bomb limit
MAX_ZIP_DEPTH: int = 4
_CHUNK_SIZE: int = 64 * 1024

SAFE_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)

NS: dict[str, str] = {
    "edefter": "http://www.edefter.gov.tr",
    "gl-cor": "http://www.xbrl.org/int/gl/cor/2006-10-25",
    "xbrli": "http://www.xbrl.org/2003/instance",
    "xades": "http://uri.etsi.org/01903/v1.3.2#",
}

TURKISH_MONTHS: dict[int, str] = {
    1: "Ocak",
    2: "Şubat",
    3: "Mart",
    4: "Nisan",
    5: "Mayıs",
    6: "Haziran",
    7: "Temmuz",
    8: "Ağustos",
    9: "Eylül",
    10: "Ekim",
    11: "Kasım",
    12: "Aralık",
}

_BOOK_LABELS: dict[str, str] = {
    "ledger": "Kebir Defteri",
    "journal": "Yevmiye Defteri",
}


class ZipBombError(ValueError):
    """Raised when archive decompression exceeds the configured safety byte limit."""


class XmlDecodeError(ValueError):
    """Raised when XML bytes cannot be decoded with any supported Turkish/UTF-8 encoding."""


@dataclass(frozen=True, slots=True)
class XmlSource:
    """Represents a single XML input from disk, a ZIP archive, or a nested ZIP archive."""

    source_path: Path
    arc_chain: tuple[str, ...] = ()
    base_dir: Path | None = None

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

    @property
    def source_label(self) -> str:
        """ZIP archive name for archived XMLs, or folder/file name for standalone XMLs."""
        if self.arc_chain:
            return self.source_path.name
        if self.base_dir is not None:
            return self.base_dir.name or self.source_path.name
        return self.source_path.name


@dataclass(frozen=True, slots=True)
class BeratRecord:
    """Parsed metadata and raw XML root for a single e-Defter Berat XML."""

    source: XmlSource
    xml_root: etree._Element
    entries_type: str
    book_label: str
    period_start: str
    period_ym: str
    period_display: str
    book_and_period: str
    unique_id: str
    creation_date_raw: str
    creation_date_tr: str
    ettn: str
    vkn: str
    source_zip: str
    is_gib_approved: bool

    @property
    def dedup_key(self) -> tuple[str, str]:
        ident = self.ettn or self.unique_id or self.source.display_name
        return (ident, self.entries_type or self.book_label)


class ByteBudget:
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


def is_ignored_name(name: str) -> bool:
    norm = name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    return "__MACOSX" in parts or (bool(parts) and parts[-1].startswith("._"))


def is_berat_filename(name: str) -> bool:
    """Return True when filename matches GİB Berat markers (-KB- or -YB-)."""
    upper = Path(name.replace("\\", "/")).name.upper()
    return "-KB-" in upper or "-YB-" in upper


def read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, budget: ByteBudget) -> bytes:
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


def normalize_xml_for_lxml(xml_text: str) -> bytes:
    """Strip non-UTF8 encoding attribute because xml_text is already decoded Unicode."""
    cleaned = re.sub(
        r'^(<\?xml\b[^>]*?)\s+encoding\s*=\s*["\'][^"\']*["\']',
        r"\1",
        xml_text.lstrip(),
        count=1,
        flags=re.IGNORECASE,
    )
    return cleaned.encode("utf-8")


def _walk_zip(
    zf: zipfile.ZipFile,
    root_zip: Path,
    prefix_chain: tuple[str, ...],
    depth: int,
    budget: ByteBudget,
    *,
    all_xml: bool,
    sources: list[XmlSource],
    embedded_xslt: list[bytes],
) -> None:
    if depth > MAX_ZIP_DEPTH:
        raise ZipBombError(f"İç içe ZIP derinlik sınırı aşıldı (>{MAX_ZIP_DEPTH}).")

    for name in sorted(zf.namelist()):
        if name.endswith("/") or is_ignored_name(name):
            continue
        lower = name.lower()
        chain = (*prefix_chain, name)
        base_name = Path(name.replace("\\", "/")).name.lower()
        if base_name == "berat.xslt" and not embedded_xslt:
            embedded_xslt.append(read_zip_member_bounded(zf, name, budget))
        elif lower.endswith(".xml"):
            if all_xml or is_berat_filename(name):
                sources.append(XmlSource(source_path=root_zip, arc_chain=chain))
        elif lower.endswith(".zip"):
            nested_bytes = read_zip_member_bounded(zf, name, budget)
            with zipfile.ZipFile(io.BytesIO(nested_bytes), "r") as nested_zf:
                _walk_zip(
                    nested_zf,
                    root_zip,
                    chain,
                    depth + 1,
                    budget,
                    all_xml=all_xml,
                    sources=sources,
                    embedded_xslt=embedded_xslt,
                )


def discover_sources(
    input_path: Path,
    *,
    recursive: bool = False,
    all_xml: bool = False,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[list[XmlSource], bytes | None, list[tuple[str, str]]]:
    """Discover XMLs (filtered to Berat -KB-/-YB- by default) and any embedded berat.xslt."""
    target = input_path.expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Girdi yolu bulunamadı: {target}")

    sources: list[XmlSource] = []
    embedded_xslt: list[bytes] = []
    errors: list[tuple[str, str]] = []
    budget = ByteBudget(max_decompressed_bytes)

    if target.is_file():
        candidates = [target]
        base_dir = target.parent
    else:
        iterator = target.rglob("*") if recursive else target.iterdir()
        candidates = sorted(p for p in iterator if p.is_file() and not is_ignored_name(p.name))
        base_dir = target

    for path in candidates:
        suffix = path.suffix.lower()
        if suffix == ".xml":
            if all_xml or target.is_file() or is_berat_filename(path.name):
                sources.append(XmlSource(source_path=path, base_dir=base_dir))
        elif suffix == ".zip":
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    _walk_zip(
                        zf,
                        path,
                        (),
                        1,
                        budget,
                        all_xml=all_xml,
                        sources=sources,
                        embedded_xslt=embedded_xslt,
                    )
            except Exception as exc:
                msg = re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}").strip()[:240]
                errors.append((path.name, msg))

    return sources, (embedded_xslt[0] if embedded_xslt else None), errors


def read_xml_source_bytes(
    source: XmlSource,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    budget: ByteBudget | None = None,
) -> bytes:
    """Read XML bytes directly from disk or traverse nested ZIPs in memory with byte limit."""
    if not source.arc_chain:
        return source.source_path.read_bytes()

    active_budget = budget if budget is not None else ByteBudget(max_bytes)
    with zipfile.ZipFile(source.source_path, "r") as root_zf:
        current_zf = root_zf
        stack: list[zipfile.ZipFile] = []
        try:
            for member in source.arc_chain[:-1]:
                nested_bytes = read_zip_member_bounded(current_zf, member, active_budget)
                nested_zf = zipfile.ZipFile(io.BytesIO(nested_bytes), "r")
                stack.append(nested_zf)
                current_zf = nested_zf
            return read_zip_member_bounded(current_zf, source.arc_chain[-1], active_budget)
        finally:
            for zf in reversed(stack):
                zf.close()


def _xpath_first(root: etree._Element, expr: str) -> str:
    matches = root.xpath(expr, namespaces=NS)
    if not matches:
        return ""
    first = matches[0]
    if isinstance(first, str):
        return first.strip()
    return (first.text or "").strip()


def _format_period_ym(date_str: str) -> tuple[str, str]:
    m = re.match(r"^(\d{4})-(\d{2})-\d{2}$", date_str.strip())
    if not m:
        return ("9999-99", date_str or "-")
    year, month = int(m.group(1)), int(m.group(2))
    month_name = TURKISH_MONTHS.get(month, f"{month:02d}")
    return (f"{year:04d}-{month:02d}", f"{year:04d}-{month_name}")


def _format_date_tr(date_str: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", date_str.strip())
    if not m:
        return date_str or "-"
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"


def parse_berat_record(source: XmlSource, xml_text: str) -> BeratRecord:
    """Parse GİB Berat XML metadata using exact XBRL/e-Defter XPath mappings."""
    root = etree.fromstring(normalize_xml_for_lxml(xml_text), parser=SAFE_XML_PARSER)

    entries_type = _xpath_first(root, "//gl-cor:documentInfo/gl-cor:entriesType").lower()
    if not entries_type:
        upper = source.xml_stem.upper()
        if "-KB-" in upper:
            entries_type = "ledger"
        elif "-YB-" in upper:
            entries_type = "journal"

    book_label = _BOOK_LABELS.get(entries_type, "e-Defter Beratı")
    period_start = _xpath_first(root, "//gl-cor:documentInfo/gl-cor:periodCoveredStart")
    period_ym, period_display = _format_period_ym(period_start)
    book_and_period = f"{book_label} / {period_display}" if period_display != "-" else book_label

    unique_id = _xpath_first(root, "//gl-cor:documentInfo/gl-cor:uniqueID")
    creation_raw = _xpath_first(root, "//gl-cor:documentInfo/gl-cor:creationDate")
    creation_tr = _format_date_tr(creation_raw)
    ettn = _xpath_first(root, "//xbrli:context/xbrli:entity/xbrli:segment/gl-cor:uniqueID")
    vkn = _xpath_first(
        root, '//xbrli:context/xbrli:entity/xbrli:identifier[@scheme="http://www.gib.gov.tr"]'
    )
    if not vkn:
        vkn = _xpath_first(root, "//xbrli:context/xbrli:entity/xbrli:identifier")

    counter_sigs = root.xpath(".//xades:CounterSignature", namespaces=NS)
    if not counter_sigs:
        counter_sigs = root.xpath('.//*[local-name()="CounterSignature"]')
    is_gib_approved = bool(counter_sigs)

    return BeratRecord(
        source=source,
        xml_root=root,
        entries_type=entries_type,
        book_label=book_label,
        period_start=period_start,
        period_ym=period_ym,
        period_display=period_display,
        book_and_period=book_and_period,
        unique_id=unique_id,
        creation_date_raw=creation_raw,
        creation_date_tr=creation_tr,
        ettn=ettn,
        vkn=vkn,
        source_zip=source.source_label,
        is_gib_approved=is_gib_approved,
    )


def deduplicate_gib_records(
    records: list[BeratRecord],
    *,
    include_unsigned: bool = False,
) -> tuple[list[BeratRecord], int]:
    """Prefer GİB-approved Berat records over unsigned duplicates unless include_unsigned=True."""
    if include_unsigned:
        return list(records), 0

    has_gib: set[tuple[str, str]] = {r.dedup_key for r in records if r.is_gib_approved}
    kept: list[BeratRecord] = []
    seen_gib: set[tuple[str, str]] = set()
    dropped = 0

    for rec in records:
        key = rec.dedup_key
        if key in has_gib:
            if not rec.is_gib_approved or key in seen_gib:
                dropped += 1
                continue
            seen_gib.add(key)
        kept.append(rec)

    return kept, dropped
