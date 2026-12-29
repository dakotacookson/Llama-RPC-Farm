"""Harness document-ingest helpers (moved from routes/assistant.py).

routes.assistant re-exports every name here; import from there or from this module."""
import io
import json
import pydantic
import re


class DocFile(pydantic.BaseModel):
    filename: str
    data_b64: str


class IngestIn(pydantic.BaseModel):
    collection: str
    model: str
    files: list[DocFile] = []
    chunk_size: int = 900
    overlap: int = 120
    distance: str = "Cosine"


_TEXT_EXT = {"txt", "md", "markdown", "rst", "log", "csv", "tsv", "json",
             "toml", "ini", "cfg",
             "yaml", "yml", "toml", "ini", "cfg", "xml", "html", "htm",
             "py", "js", "ts", "tsx", "jsx", "sh", "css", "sql", "c", "h",
             "cpp", "go", "rs", "java"}


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
                 ("&gt;", ">"), ("&#39;", "'"), ("&quot;", '"')):
        text = text.replace(a, b)
    return re.sub(r"[ \t]+", " ", text)


def _csv_to_text(text: str, delimiter: str) -> str:
    """Stdlib CSV/TSV -> Markdown table; capped so huge files stay sane."""
    import csv
    import io as _io
    try:
        rows = []
        for i, row in enumerate(csv.reader(_io.StringIO(text),
                                           delimiter=delimiter)):
            if i >= 5000:
                rows.append(["... truncated ..."])
                break
            cells = []
            for c in row[:100]:
                c = str(c or "").replace("|", "\\|").replace("\n", " ")
                cells.append(c[:500])
            rows.append(cells)
    except Exception:
        return text
    if not rows:
        return text
    def line(cells):
        return "| " + " | ".join(cells) + " |"
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = [line(rows[0]), "| " + " | ".join(["---"] * width) + " |"]
    out += [line(r) for r in rows[1:]]
    return "\n".join(out)


def _markitdown_text(data: bytes, ext: str):
    try:
        from markitdown import MarkItDown
        res = MarkItDown().convert_stream(
            io.BytesIO(data), file_extension="." + ext)
        text = str(getattr(res, "text_content", "") or "")
        return text if text.strip() else None
    except Exception:
        return None


def extract_text(filename: str, data: bytes) -> str:
    """Best-effort text extraction for common document types."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext in ("pdf", "docx", "pptx", "xlsx", "xlsm", "csv", "tsv",
               "html", "htm", "xml", "json", "epub", "rtf", "odt",
               "ods", "odp", "eml", "msg", "ipynb", "zip"):
        converted = _markitdown_text(data, ext)
        if converted:
            return converted
    if ext in ("csv", "tsv"):
        text = data.decode("utf-8", "replace")
        return _csv_to_text(text, "\t" if ext == "tsv" else ",")
    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except Exception:
            raise ValueError("PDF support needs the 'pypdf' package")
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    if ext in ("docx", "doc"):
        try:
            import docx
        except Exception:
            raise ValueError("DOCX support needs the 'python-docx' package")
        document = docx.Document(io.BytesIO(data))
        return "\n".join(p.text for p in document.paragraphs)
    if ext in ("xlsx", "xlsm"):
        try:
            import openpyxl
        except Exception:
            raise ValueError("XLSX support needs the 'openpyxl' package")
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True,
                                    data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"# Sheet: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                if any(cells):
                    out.append("\t".join(cells))
        return "\n".join(out)
    text = data.decode("utf-8", "replace")
    if ext in ("html", "htm", "xml"):
        return _strip_html(text)
    if ext in ("json",):
        try:
            return json.dumps(json.loads(text), indent=2)
        except Exception:
            return text
    if ext in _TEXT_EXT or not ext:
        return text
    # unknown binary type: refuse rather than embed garbage
    raise ValueError(f"unsupported file type '.{ext}'")


class AnswerItem(pydantic.BaseModel):
    selected: list[str] = []
    custom: str = ""


class AnswerIn(pydantic.BaseModel):
    question_id: str
    # one entry per question in the form; legacy single answers still work
    answers: list[AnswerItem] = []
    selected: list[str] = []
    custom: str = ""


class CommandsBulkIn(pydantic.BaseModel):
    commands: list = []


class WorkspaceIn(pydantic.BaseModel):
    workspace: str = ""
    harness_id: str = ""


class HarnessResultIn(pydantic.BaseModel):
    id: str
    exit_code: int = 0
    output: str = ""
    data: dict | list | None = None


class DesktopWorkspaceIn(pydantic.BaseModel):
    path: str = ""
