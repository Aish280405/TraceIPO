from app.core.config import Settings
from app.core.errors import ParseError
from app.documents.parsers.common import ParsedPage, ParsedTable, Parser
from app.documents.parsers.image import ImageParser
from app.documents.parsers.office import CsvParser, DocxParser, XlsxParser
from app.documents.parsers.pdf import PdfParser

PARSERS = {
    "pdf": PdfParser,
    "png": ImageParser,
    "jpeg": ImageParser,
    "xlsx": XlsxParser,
    "docx": DocxParser,
    "csv": CsvParser,
}


def open_parser(detected_type: str, path: str, settings: Settings) -> Parser:
    try:
        return PARSERS[detected_type](path, settings)
    except KeyError as exc:
        raise ParseError(f"No parser for type '{detected_type}'") from exc


__all__ = ["ParsedPage", "ParsedTable", "Parser", "open_parser"]
