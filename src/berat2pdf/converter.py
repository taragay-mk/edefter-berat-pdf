"""Core XML/ZIP discovery, lxml Berat XML->HTML rendering, and Playwright PDF conversion."""

from __future__ import annotations

import html
import io
import os
import re
import shutil
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from lxml import etree
from playwright.sync_api import sync_playwright

ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9")
DEFAULT_MAX_DECOMPRESSED_BYTES: int = 250 * 1024 * 1024  # 250 MB zip-bomb limit
MAX_ZIP_DEPTH: int = 4
_CHUNK_SIZE: int = 64 * 1024

_SAFE_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
_NON_BERAT_ROOTS = frozenset({"defter", "defterraporu"})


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
class SignatureInfo:
    """Digital signature / timestamp summary extracted from a Berat XML."""

    role: str
    subject: str
    signing_time: str
    digest: str


@dataclass(frozen=True, slots=True)
class TaxDetailRow:
    """Single account row in the Berat 'Vergi Detayı' table."""

    account_code: str
    account_name: str
    debit: str
    credit: str


@dataclass(frozen=True, slots=True)
class BeratDocument:
    """Structured metadata extracted from a GİB e-Defter Berat (or generic) XML."""

    source_name: str
    book_type: str
    gib_approved: bool
    tax_id: str
    entity_name: str
    address: str
    contact: str
    accountant_name: str
    accountant_contact: str
    document_id: str
    ettn: str
    creation_date: str
    period_start: str
    period_end: str
    fiscal_start: str
    fiscal_end: str
    source_app: str
    comment: str
    book_size_mb: str
    entry_count: str
    total_debit: str
    total_credit: str
    currency: str
    tax_rows: tuple[TaxDetailRow, ...]
    signatures: tuple[SignatureInfo, ...]
    extra_fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class ConversionItemResult:
    """Outcome for a single discovered XML source or broken archive."""

    source_name: str
    output_path: Path | None
    success: bool
    duration_sec: float
    skipped: bool = False
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ConversionSummary:
    """Aggregate report for a conversion batch."""

    total: int
    succeeded: int
    failed: int
    skipped: int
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


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    if ":" in tag:
        return tag.rsplit(":", 1)[1]
    return tag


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


def _normalize_xml_for_lxml(xml_text: str) -> bytes:
    """Strip any non-UTF8 encoding attribute because xml_text is already a decoded Unicode str."""
    cleaned = re.sub(
        r'^(<\?xml\b[^>]*?)\s+encoding\s*=\s*["\'][^"\']*["\']',
        r"\1",
        xml_text.lstrip(),
        count=1,
        flags=re.IGNORECASE,
    )
    return cleaned.encode("utf-8")


def _first_text(fields: dict[str, list[str]], *names: str) -> str:
    for name in names:
        vals = fields.get(name.lower())
        if vals:
            return vals[0]
    return ""


def _join_unique(fields: dict[str, list[str]], *names: str, sep: str = ", ") -> str:
    seen: list[str] = []
    for name in names:
        for val in fields.get(name.lower(), ()):
            if val not in seen:
                seen.append(val)
    return sep.join(seen)


def _extract_signatures(root: etree._Element) -> tuple[SignatureInfo, ...]:
    sigs: list[SignatureInfo] = []
    for sig_el in root.iter():
        if _local_name(sig_el.tag).lower() != "signature":
            continue
        sub_fields: dict[str, list[str]] = {}
        for child in sig_el.iter():
            txt = re.sub(r"\s+", "", (child.text or ""))
            if txt:
                sub_fields.setdefault(_local_name(child.tag).lower(), []).append(
                    (child.text or "").strip()
                )
        subject = _first_text(sub_fields, "x509subjectname", "subjectname")
        signing_time = _first_text(sub_fields, "signingtime", "timestamp")
        sig_val = _first_text(sub_fields, "signaturevalue", "digestvalue")
        is_gib = "gelir idaresi" in subject.lower() or "gib" in subject.lower()
        role = (
            "GİB Onay Bilgileri"
            if (is_gib or len(sigs) >= 1)
            else "Berat'a Konu Olan Dokümanın İmza Değeri"
        )
        sigs.append(
            SignatureInfo(
                role=role,
                subject=subject or "-",
                signing_time=signing_time or "-",
                digest=re.sub(r"\s+", "", sig_val) or "-",
            )
        )
    return tuple(sigs)


def _extract_tax_rows(root: etree._Element) -> tuple[TaxDetailRow, ...]:
    """Extract account-level Borç/Alacak rows from gl-cor:entryDetail elements."""
    grouped: dict[str, dict[str, str]] = {}
    order: list[str] = []
    for el in root.iter():
        if _local_name(el.tag).lower() != "entrydetail":
            continue
        sub: dict[str, str] = {}
        for child in el.iter():
            if not len(child):
                val = (child.text or "").strip()
                if val:
                    sub[_local_name(child.tag).lower()] = val
        code = sub.get("accountmainid", "")
        if not code:
            continue
        name = sub.get("accountmaindescription", "-")
        dc = sub.get("debitcreditcode", "").upper()
        amt = sub.get("amount", "0.00")
        if code not in grouped:
            grouped[code] = {"name": name, "D": "0.00", "C": "0.00"}
            order.append(code)
        if dc in {"D", "C"}:
            grouped[code][dc] = amt

    return tuple(
        TaxDetailRow(
            account_code=code,
            account_name=grouped[code]["name"],
            debit=grouped[code]["D"],
            credit=grouped[code]["C"],
        )
        for code in order
    )


_MAPPED_KEYS = frozenset(
    {
        "identifier",
        "organizationidentifier",
        "organizationdescription",
        "vkn",
        "tckn",
        "entityname",
        "organizationname",
        "unvan",
        "organizationaddressstreet",
        "organizationaddressstreet2",
        "organizationbuildingnumber",
        "organizationaddresscity",
        "organizationaddressziporpostalcode",
        "organizationaddresscountry",
        "organizationaddressline1",
        "organizationaddressline2",
        "street",
        "city",
        "country",
        "adres",
        "phonenumberdescription",
        "phonenumber",
        "entityfaxnumber",
        "entityemailaddress",
        "websiteurl",
        "businessdescription",
        "accountantname",
        "accountantbuildingnumber",
        "accountantstreet",
        "accountantaddressstreet2",
        "accountantcity",
        "accountantcountry",
        "accountantziporpostalcode",
        "accountantengagementtypedescription",
        "accountantcontactphonenumberdescription",
        "accountantcontactphonenumber",
        "accountantcontactfaxnumber",
        "accountantcontactemailaddress",
        "creator",
        "entriestype",
        "language",
        "uniqueid",
        "belgeno",
        "beratno",
        "creationdate",
        "olusturmatarihi",
        "periodcoveredstart",
        "periodcoveredend",
        "donembaslangic",
        "donembitis",
        "donem",
        "fiscalyearstart",
        "fiscalyearend",
        "sourceapplication",
        "yazilim",
        "entriescomment",
        "aciklama",
        "numberofentries",
        "measurablequantity",
        "totaldebit",
        "toplamborc",
        "borc",
        "totalcredit",
        "toplamalacak",
        "alacak",
        "parabirimi",
        "currency",
        "measure",
        "instant",
        "qualifierentry",
        "linenumber",
        "accountmainid",
        "accountmaindescription",
        "amount",
        "debitcreditcode",
        "xbrlinclude",
        "signaturevalue",
        "digestvalue",
        "x509certificate",
        "x509subjectname",
        "signingtime",
    }
)


def parse_berat_xml(xml_text: str, source_name: str = "") -> BeratDocument:
    """Parse GİB e-Defter Berat (or generic Berat) XML into structured fields using lxml."""
    root = etree.fromstring(_normalize_xml_for_lxml(xml_text), parser=_SAFE_XML_PARSER)
    return _parse_berat_element(root, source_name=source_name)


def _parse_berat_element(root: etree._Element, source_name: str = "") -> BeratDocument:
    fields: dict[str, list[str]] = {}
    extra: list[tuple[str, str]] = []
    seen_extra: set[tuple[str, str]] = set()
    context_unique_id = ""
    docinfo_unique_id = ""

    def walk(el: etree._Element, *, in_sig: bool = False, section: str = "") -> None:
        nonlocal context_unique_id, docinfo_unique_id
        lname = _local_name(el.tag)
        lkey = lname.lower()
        if in_sig or lkey == "signature":
            return
        cur_section = lkey if lkey in {"segment", "documentinfo"} else section
        if len(el):
            for child in el:
                walk(child, in_sig=False, section=cur_section)
            return
        txt = re.sub(r"\s+", " ", (el.text or "")).strip()
        if not lname or not txt:
            return
        if lkey == "uniqueid":
            if cur_section == "segment" and not context_unique_id:
                context_unique_id = txt
            elif cur_section == "documentinfo" and not docinfo_unique_id:
                docinfo_unique_id = txt
        fields.setdefault(lkey, []).append(txt)
        if lkey not in _MAPPED_KEYS and (lname, txt) not in seen_extra and len(extra) < 16:
            seen_extra.add((lname, txt))
            extra.append((lname, txt))

    walk(root)

    entries_type = _first_text(fields, "entriestype").lower()
    src_upper = source_name.upper()
    if (
        "ledger" in entries_type
        or "-KB-" in src_upper
        or "KEBİR" in src_upper
        or "KEBIR" in src_upper
    ):
        book_type = "BÜYÜK DEFTER (KEBİR) BERATI"
    elif (
        "journal" in entries_type
        or "-YB-" in src_upper
        or "YEVMİYE" in src_upper
        or "YEVMIYE" in src_upper
    ):
        book_type = "YEVMİYE DEFTERİ BERATI"
    else:
        book_type = "e-DEFTER BERATI"

    signatures = _extract_signatures(root)
    gib_approved = (
        "GIB-" in src_upper
        or len(signatures) >= 2
        or any("gelir idaresi" in s.subject.lower() for s in signatures)
    )

    currency = _first_text(fields, "parabirimi", "currency") or "TRY"
    for el in root.iter():
        if _local_name(el.tag).lower() in {"unitref", "measure"}:
            val = (el.text or "").strip()
            if "iso4217:" in val.lower():
                currency = val.split(":", 1)[1].upper()
                break

    # In GİB e-Defter XBRL, xbrli:identifier holds VKN/TCKN and gl-bus:organizationIdentifier
    # holds Ünvan. For simplified custom XMLs where <vkn>/<tckn> and <unvan> exist, fall back.
    vkn = _first_text(fields, "identifier", "vkn", "tckn")
    org_id = _first_text(fields, "organizationidentifier")
    org_desc = _first_text(
        fields, "organizationdescription", "entityname", "organizationname", "unvan"
    )
    if not vkn and org_id.isdigit():
        vkn = org_id
        entity_name = org_desc or "-"
    else:
        if not vkn:
            vkn = "-"
        entity_name = (
            org_id
            if org_id and not org_id.isdigit()
            else (org_desc if org_desc and org_desc.lower() != "kurum unvanı" else "-")
        )

    address = _join_unique(
        fields,
        "organizationaddressstreet",
        "organizationaddressstreet2",
        "organizationbuildingnumber",
        "organizationaddresscity",
        "organizationaddressziporpostalcode",
        "organizationaddresscountry",
        "organizationaddressline1",
        "organizationaddressline2",
        "street",
        "city",
        "adres",
    )
    contact = _join_unique(fields, "phonenumber", "entityemailaddress", "websiteurl", sep=" • ")
    accountant_name = _first_text(fields, "accountantname", "creator") or "-"
    accountant_contact = _join_unique(
        fields, "accountantcontactphonenumber", "accountantcontactemailaddress", sep=" • "
    )

    tax_rows = _extract_tax_rows(root)
    total_debit = _first_text(fields, "totaldebit", "toplamborc", "borc")
    total_credit = _first_text(fields, "totalcredit", "toplamalacak", "alacak")
    if (not total_debit or not total_credit) and tax_rows:
        d_sum = sum((Decimal(r.debit.replace(",", ".")) for r in tax_rows), Decimal("0.00"))
        c_sum = sum((Decimal(r.credit.replace(",", ".")) for r in tax_rows), Decimal("0.00"))
        total_debit = total_debit or f"{d_sum:.2f}"
        total_credit = total_credit or f"{c_sum:.2f}"

    return BeratDocument(
        source_name=source_name,
        book_type=book_type,
        gib_approved=gib_approved,
        tax_id=vkn,
        entity_name=entity_name or "-",
        address=address or "-",
        contact=contact or "-",
        accountant_name=accountant_name,
        accountant_contact=accountant_contact or "-",
        document_id=docinfo_unique_id
        or _first_text(fields, "uniqueid", "belgeno", "beratno")
        or "-",
        ettn=context_unique_id or "-",
        creation_date=_first_text(fields, "creationdate", "olusturmatarihi") or "-",
        period_start=_first_text(fields, "periodcoveredstart", "donembaslangic", "donem") or "-",
        period_end=_first_text(fields, "periodcoveredend", "donembitis") or "-",
        fiscal_start=_first_text(fields, "fiscalyearstart") or "-",
        fiscal_end=_first_text(fields, "fiscalyearend") or "-",
        source_app=_first_text(fields, "sourceapplication", "yazilim") or "-",
        comment=_first_text(fields, "entriescomment", "aciklama") or "-",
        book_size_mb=_first_text(fields, "measurablequantity") or "-",
        entry_count=_first_text(fields, "numberofentries") or "-",
        total_debit=total_debit or "-",
        total_credit=total_credit or "-",
        currency=currency,
        tax_rows=tax_rows,
        signatures=signatures,
        extra_fields=tuple(extra),
    )


def _fmt_date(val: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:T(.*))?$", val.strip())
    if not m:
        return val
    base = f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return f"{base} {m.group(4)}" if m.group(4) else base


def _fmt_amount(val: str, currency: str = "") -> str:
    if not val or val == "-":
        return "-"
    try:
        num = Decimal(val.replace(",", "."))
        formatted = f"{num:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
        return f"{formatted} {currency}".strip()
    except InvalidOperation:
        return val


def render_berat_html(doc: BeratDocument, *, landscape: bool = False) -> str:
    """Render a parsed BeratDocument into an official-style A4 HTML document."""
    esc = html.escape
    page_size = "A4 landscape" if landscape else "A4 portrait"
    status_badge = (
        '<span class="badge badge-gib">GİB ONAYLI BERAT</span>'
        if doc.gib_approved
        else '<span class="badge badge-taxpayer">MÜKELLEF BERATI</span>'
    )
    period_str = (
        f"{_fmt_date(doc.period_start)} – {_fmt_date(doc.period_end)}"
        if doc.period_end != "-"
        else _fmt_date(doc.period_start)
    )
    fiscal_str = (
        f"{_fmt_date(doc.fiscal_start)} – {_fmt_date(doc.fiscal_end)}"
        if doc.fiscal_start != "-" and doc.fiscal_end != "-"
        else "-"
    )
    size_str = f"{doc.book_size_mb} MB" if doc.book_size_mb != "-" else "-"

    if doc.tax_rows:
        tax_rows_html = "".join(
            f"""
            <tr>
              <td class="mono">{esc(r.account_code)}</td>
              <td>{esc(r.account_name)}</td>
              <td class="num">{esc(_fmt_amount(r.debit))}</td>
              <td class="num">{esc(_fmt_amount(r.credit))}</td>
            </tr>
            """
            for r in doc.tax_rows
        )
        totals_section = f"""
        <div class="section">
          <div class="section-title">Vergi Detayı (Dönem İçi Değişiklikler)</div>
          <table>
            <thead>
              <tr>
                <th style="width:14%">Hesap Kodu</th>
                <th>Hesap Adı</th>
                <th style="width:20%;text-align:right">Borç ({esc(doc.currency)})</th>
                <th style="width:20%;text-align:right">Alacak ({esc(doc.currency)})</th>
              </tr>
            </thead>
            <tbody>{tax_rows_html}</tbody>
          </table>
        </div>
        """
    else:
        totals_section = f"""
        <div class="totals-grid">
          <div class="total-box">
            <div class="k">Toplam Borç</div>
            <div class="v">{esc(_fmt_amount(doc.total_debit, doc.currency))}</div>
          </div>
          <div class="total-box">
            <div class="k">Toplam Alacak</div>
            <div class="v">{esc(_fmt_amount(doc.total_credit, doc.currency))}</div>
          </div>
        </div>
        """

    sig_blocks_list: list[str] = []
    for s in doc.signatures:
        meta_html = (
            f'<div class="sig-meta">{esc(s.subject)} • {esc(_fmt_date(s.signing_time))}</div>'
            if s.subject != "-" or s.signing_time != "-"
            else ""
        )
        sig_blocks_list.append(
            f'<div class="section">'
            f'<div class="section-title">{esc(s.role)}</div>'
            f'<div class="sig-box mono">{esc(s.digest)}</div>'
            f"{meta_html}</div>"
        )
    sig_blocks = "".join(sig_blocks_list)

    extra_rows = "".join(
        f"<tr><td class='lbl'>{esc(k)}</td><td>{esc(v)}</td></tr>" for k, v in doc.extra_fields
    )
    extra_section = (
        f"""
        <div class="section">
          <div class="section-title">Ek XML Alanları</div>
          <table class="kv-table"><tbody>{extra_rows}</tbody></table>
        </div>
        """
        if doc.extra_fields
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<title>{esc(doc.book_type)}</title>
<style>
  @page {{ size: {page_size}; margin: 11mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "DejaVu Sans", "Liberation Sans", Arial, sans-serif;
    font-size: 10.5px;
    color: #1a2433;
    margin: 0;
    padding: 0;
    background: #fff;
  }}
  .frame {{
    border: 1.5px solid #1e3a5f;
    border-radius: 6px;
    padding: 14px 16px;
  }}
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 2px solid #1e3a5f;
    padding-bottom: 9px;
    margin-bottom: 12px;
  }}
  .header-title h1 {{
    margin: 0 0 3px 0;
    font-size: 15px;
    color: #1e3a5f;
    letter-spacing: 0.3px;
  }}
  .header-title p {{
    margin: 0;
    font-size: 9.5px;
    color: #4b5563;
  }}
  .badge {{
    display: inline-block;
    padding: 5px 10px;
    border-radius: 4px;
    font-size: 10px;
    font-weight: 700;
  }}
  .badge-gib {{ background: #e6f4ea; color: #137333; border: 1px solid #a8dab5; }}
  .badge-taxpayer {{ background: #e8f0fe; color: #1967d2; border: 1px solid #aecbfa; }}
  .grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    margin-bottom: 10px;
  }}
  .section {{ margin-bottom: 10px; }}
  .section-title {{
    background: #f1f5f9;
    color: #1e3a5f;
    font-weight: 700;
    font-size: 10px;
    padding: 4px 8px;
    border-left: 3px solid #1e3a5f;
    margin-bottom: 5px;
  }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{
    border: 1px solid #cbd5e1;
    padding: 4px 6px;
    text-align: left;
    vertical-align: top;
    word-break: break-word;
  }}
  th {{ background: #f8fafc; color: #334155; font-weight: 700; font-size: 9.5px; }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .kv-table td.lbl {{
    width: 36%;
    font-weight: 700;
    color: #334155;
    background: #f8fafc;
  }}
  .totals-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    margin-bottom: 10px;
  }}
  .total-box {{
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 7px 10px;
    background: #f8fafc;
  }}
  .total-box .k {{ font-size: 9.5px; color: #475569; margin-bottom: 2px; }}
  .total-box .v {{ font-size: 13px; font-weight: 700; color: #0f172a; }}
  .sig-box {{
    border: 1px solid #cbd5e1;
    background: #f8fafc;
    padding: 6px 8px;
    font-size: 8.5px;
    word-break: break-all;
    line-height: 1.35;
  }}
  .sig-meta {{ font-size: 8.5px; color: #475569; margin-top: 3px; }}
  .mono {{ font-family: "DejaVu Sans Mono", monospace; font-size: 9px; }}
  .footer {{
    margin-top: 8px;
    padding-top: 5px;
    border-top: 1px solid #e2e8f0;
    font-size: 8.5px;
    color: #64748b;
    display: flex;
    justify-content: space-between;
  }}
</style>
</head>
<body>
  <div class="frame">
    <div class="header">
      <div class="header-title">
        <h1>{esc(doc.book_type)}</h1>
        <p>T.C. Hazine ve Maliye Bakanlığı • Gelir İdaresi Başkanlığı e-Defter Beratı</p>
      </div>
      <div>{status_badge}</div>
    </div>

    <div class="grid">
      <div class="section">
        <div class="section-title">Mükellef Bilgileri</div>
        <table class="kv-table">
          <tbody>
            <tr><td class="lbl">VKN / TCKN</td><td class="mono">{esc(doc.tax_id)}</td></tr>
            <tr><td class="lbl">Ünvan / Ad Soyad</td><td>{esc(doc.entity_name)}</td></tr>
            <tr><td class="lbl">Adres</td><td>{esc(doc.address)}</td></tr>
            <tr><td class="lbl">İletişim</td><td>{esc(doc.contact)}</td></tr>
          </tbody>
        </table>
      </div>
      <div class="section">
        <div class="section-title">Meslek Mensubu ve Defter Bilgileri</div>
        <table class="kv-table">
          <tbody>
            <tr><td class="lbl">Meslek Mensubu</td><td>{esc(doc.accountant_name)}</td></tr>
            <tr><td class="lbl">SMMM İletişim</td><td>{esc(doc.accountant_contact)}</td></tr>
            <tr><td class="lbl">Dönem</td><td>{esc(period_str)}</td></tr>
            <tr><td class="lbl">Hesap Dönemi</td><td>{esc(fiscal_str)}</td></tr>
            <tr>
              <td class="lbl">Tekil No / ETTN</td>
              <td class="mono">{esc(doc.document_id)} / {esc(doc.ettn)}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="section">
      <div class="section-title">Doküman Detayı</div>
      <table class="kv-table">
        <tbody>
          <tr><td class="lbl">Oluşturma Tarihi</td><td>{esc(_fmt_date(doc.creation_date))}</td></tr>
          <tr>
            <td class="lbl">Defter Boyutu / Madde Sayısı</td>
            <td>{esc(size_str)} / {esc(doc.entry_count)}</td>
          </tr>
          <tr><td class="lbl">Kaynak Uygulama</td><td>{esc(doc.source_app)}</td></tr>
          <tr><td class="lbl">Açıklama</td><td>{esc(doc.comment)}</td></tr>
        </tbody>
      </table>
    </div>

    {totals_section}
    {sig_blocks}
    {extra_section}

    <div class="footer">
      <span>Kaynak: {esc(doc.source_name or "-")}</span>
      <span>edefter-berat-pdf (lxml + Playwright)</span>
    </div>
  </div>
</body>
</html>"""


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


def _compile_lxml_xslt(xsl_path: Path) -> etree.XSLT:
    """Compile an optional XSLT stylesheet once using lxml."""
    xsl_doc = etree.parse(str(xsl_path.resolve()), parser=_SAFE_XML_PARSER)
    return etree.XSLT(xsl_doc, access_control=etree.XSLTAccessControl(read_network=False))


def convert_batch(
    input_path: Path,
    output_dir: Path,
    *,
    xsl_path: Path | None = None,
    recursive: bool = False,
    landscape: bool = False,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    on_item_done: Callable[[int, int, ConversionItemResult], None] | None = None,
) -> ConversionSummary:
    """Convert all discovered Berat XMLs using lxml rendering and one browser session."""
    compiled_xslt: etree.XSLT | None = None
    if xsl_path is not None:
        resolved_xsl = xsl_path.expanduser().resolve()
        if not resolved_xsl.is_file():
            raise FileNotFoundError(f"XSLT şablon dosyası bulunamadı: {resolved_xsl}")
        compiled_xslt = _compile_lxml_xslt(resolved_xsl)

    sources, discovery_errors = discover_xml_sources(
        input_path,
        recursive=recursive,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    resolved_out = output_dir.expanduser().resolve()
    results: list[ConversionItemResult] = list(discovery_errors)

    if not sources:
        total = len(results)
        failed = sum(1 for r in results if not r.success and not r.skipped)
        return ConversionSummary(
            total=total,
            succeeded=total - failed,
            failed=failed,
            skipped=0,
            results=results,
        )

    resolved_out.mkdir(parents=True, exist_ok=True)
    reserved_paths: set[Path] = set()
    budget = _ByteBudget(max_decompressed_bytes)
    total_work = len(sources)

    with sync_playwright() as playwright:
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
                    xml_root = etree.fromstring(
                        _normalize_xml_for_lxml(xml_text), parser=_SAFE_XML_PARSER
                    )
                    root_local = _local_name(xml_root.tag).lower()
                    if root_local in _NON_BERAT_ROOTS:
                        res = ConversionItemResult(
                            source_name=src.display_name,
                            output_path=None,
                            success=True,
                            duration_sec=time.perf_counter() - t0,
                            skipped=True,
                        )
                        results.append(res)
                        if on_item_done is not None:
                            on_item_done(idx, total_work, res)
                        continue

                    if compiled_xslt is not None:
                        html_str = str(compiled_xslt(xml_root))
                    else:
                        doc = _parse_berat_element(xml_root, source_name=src.display_name)
                        html_str = render_berat_html(doc, landscape=landscape)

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

    skipped = sum(1 for r in results if r.skipped)
    succeeded = sum(1 for r in results if r.success and not r.skipped)
    failed = sum(1 for r in results if not r.success)
    return ConversionSummary(
        total=len(results),
        succeeded=succeeded,
        failed=failed,
        skipped=skipped,
        results=results,
    )
