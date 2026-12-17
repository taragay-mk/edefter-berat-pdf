"""GİB e-Defter Berat XML/ZIP to PDF modern CLI package (lxml + Playwright)."""

from berat2pdf.converter import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    ENCODINGS,
    BeratDocument,
    ConversionItemResult,
    ConversionSummary,
    SignatureInfo,
    TaxDetailRow,
    XmlDecodeError,
    XmlSource,
    ZipBombError,
    convert_batch,
    decode_xml_bytes,
    discover_xml_sources,
    parse_berat_xml,
    read_xml_source_bytes,
    render_berat_html,
    resolve_unique_pdf_path,
)

__all__ = [
    "BeratDocument",
    "ConversionItemResult",
    "ConversionSummary",
    "DEFAULT_MAX_DECOMPRESSED_BYTES",
    "ENCODINGS",
    "SignatureInfo",
    "TaxDetailRow",
    "XmlDecodeError",
    "XmlSource",
    "ZipBombError",
    "convert_batch",
    "decode_xml_bytes",
    "discover_xml_sources",
    "parse_berat_xml",
    "read_xml_source_bytes",
    "render_berat_html",
    "resolve_unique_pdf_path",
]
__version__ = "1.0.0"
