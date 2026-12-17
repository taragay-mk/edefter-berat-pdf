"""GİB e-Defter Berat XML/ZIP to PDF & Excel CLI package."""

from berat2pdf.converter import (
    ConversionItemResult,
    ConversionSummary,
    clean_html_control_chars,
    compile_xslt_bytes,
    convert_batch,
    normalize_xslt_to_1_0,
    resolve_unique_pdf_path,
    resolve_xslt_bytes,
)
from berat2pdf.parser import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    ENCODINGS,
    BeratRecord,
    XmlDecodeError,
    XmlSource,
    ZipBombError,
    decode_xml_bytes,
    deduplicate_gib_records,
    discover_sources,
    is_berat_filename,
    parse_berat_record,
    read_xml_source_bytes,
)
from berat2pdf.report import (
    COLUMNS,
    SHEET_NAME,
    default_excel_path,
    sort_berat_records,
    write_berat_excel,
)

__all__ = [
    "BeratRecord",
    "COLUMNS",
    "ConversionItemResult",
    "ConversionSummary",
    "DEFAULT_MAX_DECOMPRESSED_BYTES",
    "ENCODINGS",
    "SHEET_NAME",
    "XmlDecodeError",
    "XmlSource",
    "ZipBombError",
    "clean_html_control_chars",
    "compile_xslt_bytes",
    "convert_batch",
    "decode_xml_bytes",
    "deduplicate_gib_records",
    "default_excel_path",
    "discover_sources",
    "is_berat_filename",
    "normalize_xslt_to_1_0",
    "parse_berat_record",
    "read_xml_source_bytes",
    "resolve_unique_pdf_path",
    "resolve_xslt_bytes",
    "sort_berat_records",
    "write_berat_excel",
]
__version__ = "1.0.0"
