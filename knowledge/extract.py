"""文档正文抽取：把上传的字节变成纯文本，再交给 knowledge.ingestion 切分。

设计约束（与本仓库其他地方一致）：

* 解析库全部可选（``pip install -e ".[docs]"``），缺库时抛
  :class:`ExtractionUnavailable` 并带上安装提示，绝不静默返回空文本——空文档
  进了知识库，检索只会长期返回噪声。
* 抽取失败必须可区分：格式不支持 / 缺少解析器 / 文档加密 / 正文为空，分别对应
  不同的错误码，调用方据此决定是提示用户改格式还是运维补依赖。
* 输出上限由调用方控制，超限时截断并置 ``truncated=True``，不静默丢内容。
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".json", ".log", ".yaml", ".yml"}
HTML_SUFFIXES = {".html", ".htm"}
PDF_SUFFIXES = {".pdf"}
DOCX_SUFFIXES = {".docx"}
XLSX_SUFFIXES = {".xlsx", ".xlsm"}

SUPPORTED_SUFFIXES = (
    TEXT_SUFFIXES | HTML_SUFFIXES | PDF_SUFFIXES | DOCX_SUFFIXES | XLSX_SUFFIXES
)

DEFAULT_MAX_CHARS = 400_000

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_SPACE_RE = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


class ExtractionError(ValueError):
    """抽取失败基类，``code`` 用于在 API 层映射 HTTP 状态。"""

    code = "extraction_failed"


class UnsupportedFormat(ExtractionError):
    code = "unsupported_format"


class ExtractionUnavailable(ExtractionError):
    code = "extraction_unavailable"


class EncryptedDocument(ExtractionError):
    code = "encrypted_document"


class EmptyDocument(ExtractionError):
    code = "empty_document"


@dataclass
class ExtractedText:
    text: str
    suffix: str
    characters: int
    truncated: bool = False
    meta: dict = field(default_factory=dict)


def normalize_text(text: str) -> str:
    """统一换行、压缩空白行，避免把 PDF 的硬换行带进 chunk 边界。"""
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ")
    value = _SPACE_RE.sub(" ", value)
    value = _BLANK_LINES_RE.sub("\n\n", value)
    return value.strip()


def suffix_of(filename: str) -> str:
    name = (filename or "").strip().lower()
    dot = name.rfind(".")
    return name[dot:] if dot >= 0 else ""


def _missing(package: str, suffix: str) -> ExtractionUnavailable:
    return ExtractionUnavailable(
        f"{suffix} extractor is not installed; run: pip install -e \".[docs]\" ({package})"
    )


def _decode_text(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise UnsupportedFormat("binary content is not a text document")
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_pdf(data: bytes) -> tuple[str, dict]:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - 仅在缺可选依赖时触发
        raise _missing("pypdf", ".pdf") from None
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - 解析器异常统一成可识别错误
        raise UnsupportedFormat(f"pdf cannot be parsed ({type(exc).__name__})") from exc
    if getattr(reader, "is_encrypted", False):
        raise EncryptedDocument("pdf is password protected")
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - 单页失败不影响整本
            pages.append("")
    text = "\n\n".join(part.strip() for part in pages if part.strip())
    if not text.strip():
        raise EmptyDocument("pdf contains no extractable text; use OCR for scanned files")
    return text, {"pages": len(reader.pages)}


def _extract_docx(data: bytes) -> tuple[str, dict]:
    try:
        import docx  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover
        raise _missing("python-docx", ".docx") from None
    try:
        document = docx.Document(io.BytesIO(data))
    except (zipfile.BadZipFile, KeyError) as exc:
        raise UnsupportedFormat(f"docx cannot be parsed ({type(exc).__name__})") from exc
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFormat(f"docx cannot be parsed ({type(exc).__name__})") from exc
    blocks = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                blocks.append(" | ".join(cells))
    text = "\n".join(block for block in blocks if block and block.strip())
    if not text.strip():
        raise EmptyDocument("docx contains no text")
    return text, {"paragraphs": len(document.paragraphs), "tables": len(document.tables)}


def _extract_xlsx(data: bytes) -> tuple[str, dict]:
    try:
        import openpyxl  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover
        raise _missing("openpyxl", ".xlsx") from None
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise UnsupportedFormat(f"xlsx cannot be parsed ({type(exc).__name__})") from exc
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFormat(f"xlsx cannot be parsed ({type(exc).__name__})") from exc
    blocks: list[str] = []
    for sheet in workbook.worksheets:
        rows: list[str] = []
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if value is None else str(value) for value in row]
            if any(cell.strip() for cell in cells):
                rows.append("\t".join(cells).rstrip())
        if rows:
            blocks.append(f"# {sheet.title}\n" + "\n".join(rows))
    try:
        workbook.close()
    except Exception:  # noqa: BLE001 - 只读句柄，关闭失败不影响结果
        pass
    text = "\n\n".join(blocks)
    if not text.strip():
        raise EmptyDocument("xlsx contains no text")
    return text, {"sheets": len(workbook.sheetnames)}


def _extract_html(data: bytes) -> tuple[str, dict]:
    raw = _decode_text(data)
    without_scripts = _SCRIPT_RE.sub(" ", raw)
    text = _TAG_RE.sub(" ", without_scripts)
    text = (
        text.replace("&nbsp;", " ").replace("&amp;", "&")
        .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    )
    if not text.strip():
        raise EmptyDocument("html contains no text")
    return text, {}


def extract_text(filename: str, data: bytes, *, max_chars: int = DEFAULT_MAX_CHARS) -> ExtractedText:
    """按扩展名抽取正文；超长截断并标记，空正文抛 :class:`EmptyDocument`。"""
    if not data:
        raise EmptyDocument("uploaded file is empty")
    if max_chars <= 0:
        raise ValueError("max_chars must be > 0")

    suffix = suffix_of(filename)
    if suffix not in SUPPORTED_SUFFIXES:
        raise UnsupportedFormat(
            f"unsupported file type '{suffix or filename}'; supported: "
            + ", ".join(sorted(SUPPORTED_SUFFIXES))
        )

    if suffix in PDF_SUFFIXES:
        raw, meta = _extract_pdf(data)
    elif suffix in DOCX_SUFFIXES:
        raw, meta = _extract_docx(data)
    elif suffix in XLSX_SUFFIXES:
        raw, meta = _extract_xlsx(data)
    elif suffix in HTML_SUFFIXES:
        raw, meta = _extract_html(data)
    else:
        raw, meta = _decode_text(data), {}

    text = normalize_text(raw)
    if not text:
        raise EmptyDocument("document contains no text after normalization")

    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    return ExtractedText(
        text=text, suffix=suffix, characters=len(text), truncated=truncated,
        meta={**meta, "original_characters": len(raw) if truncated else len(text)},
    )
