"""GİB e-Defter Berat XML/ZIP to PDF modern CLI package."""

from berat2pdf.converter import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    ENCODINGS,
    ConversionItemResult,
    ConversionSummary,
    XmlDecodeError,
    XmlSource,
    ZipBombError,
    convert_batch,
    decode_xml_bytes,
    discover_xml_sources,
    read_xml_source_bytes,
    resolve_unique_pdf_path,
)

__all__ = [
    "ConversionItemResult",
    "ConversionSummary",
    "DEFAULT_MAX_DECOMPRESSED_BYTES",
    "ENCODINGS",
    "XmlDecodeError",
    "XmlSource",
    "ZipBombError",
    "convert_batch",
    "decode_xml_bytes",
    "discover_xml_sources",
    "read_xml_source_bytes",
    "resolve_unique_pdf_path",
]
__version__ = "1.0.0"
