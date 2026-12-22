"""Stdlib-only document generation for Rayek (docx / xlsx / pdf / md / txt).

No third-party libraries: docx and xlsx are zipfile + hand-written XML
(Office Open XML), PDF is a minimal hand-written writer. Arabic works
fully in docx/xlsx (RTL paragraphs, bidi runs). The PDF writer uses the
built-in Helvetica (WinAnsi) font, which has no Arabic glyphs, so Arabic
PDFs degrade gracefully with an explanatory note — prefer docx for Arabic.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

FORMATS = {"docx", "xlsx", "pdf", "md", "txt"}
_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text or ""))


def safe_filename(title: str, fmt: str) -> str:
    base = re.sub(r"[^\w\- ]+", "", (title or "document").strip(), flags=re.UNICODE)
    base = re.sub(r"\s+", "-", base).strip("-")[:60] or "document"
    return f"{base}.{fmt}"


# ---------------------------------------------------------------- docx ----
def _docx_run(text: str, bold: bool = False, size: int | None = None) -> str:
    rtl = has_arabic(text)
    props = []
    if bold:
        props.append("<w:b/>")
    if rtl:
        props.append("<w:rtl/>")
    if size:
        props.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    props.append('<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/>')
    return f"<w:r><w:rPr>{''.join(props)}</w:rPr><w:t xml:space=\"preserve\">{xml_escape(text)}</w:t></w:r>"


def _docx_runs(text: str, bold: bool = False, size: int | None = None) -> str:
    """Inline **bold** support."""
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    out = []
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(_docx_run(part[2:-2], bold=True, size=size))
        else:
            out.append(_docx_run(part, bold=bold, size=size))
    return "".join(out) or _docx_run("", bold=bold, size=size)


def _docx_para(text: str, style: str | None = None, bold: bool = False, size: int | None = None) -> str:
    rtl = has_arabic(text)
    ppr = []
    if style:
        ppr.append(f'<w:pStyle w:val="{style}"/>')
    if rtl:
        ppr.append("<w:bidi/><w:jc w:val=\"right\"/>")
    ppr.append('<w:spacing w:after="120" w:line="360" w:lineRule="auto"/>')
    return f"<w:p><w:pPr>{''.join(ppr)}</w:pPr>{_docx_runs(text, bold=bold, size=size)}</w:p>"


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 2


def _table_cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator_row(line: str) -> bool:
    return _is_table_row(line) and all(re.fullmatch(r":?-{2,}:?", c or "-") for c in _table_cells(line))


def _docx_table(rows: list[list[str]]) -> str:
    cols = max((len(r) for r in rows), default=1)
    grid = "".join('<w:gridCol w:w="2000"/>' for _ in range(cols))
    trs = []
    for ri, row in enumerate(rows):
        cells = []
        for ci in range(cols):
            val = row[ci] if ci < len(row) else ""
            shade = '<w:shd w:fill="DCE6F1"/>' if ri == 0 else ""
            cells.append(
                f"<w:tc><w:tcPr>{shade}<w:tcBorders>"
                + "".join(
                    f'<w:{b} w:val="single" w:sz="4" w:color="B0BEC5"/>'
                    for b in ("top", "left", "bottom", "right")
                )
                + f"</w:tcBorders></w:tcPr>{_docx_para(val, bold=(ri == 0))}</w:tc>"
            )
        trs.append(f"<w:tr>{''.join(cells)}</w:tr>")
    rtl = "<w:bidiVisual/>" if any(has_arabic(c) for r in rows for c in r) else ""
    return (
        f"<w:tbl><w:tblPr><w:tblW w:w=\"0\" w:type=\"auto\"/>{rtl}</w:tblPr>"
        f"<w:tblGrid>{grid}</w:tblGrid>{''.join(trs)}</w:tbl>"
        + _docx_para("")
    )


def build_docx(title: str, content: str) -> bytes:
    body: list[str] = []
    if title.strip():
        body.append(_docx_para(title.strip(), style="Title", bold=True, size=36))
    lines = (content or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if _is_table_row(line):
            rows = []
            while i < len(lines) and _is_table_row(lines[i]):
                if not _is_separator_row(lines[i]):
                    rows.append(_table_cells(lines[i]))
                i += 1
            if rows:
                body.append(_docx_table(rows))
            continue
        i += 1
        s = line.strip()
        if not s:
            continue
        if s.startswith("### "):
            body.append(_docx_para(s[4:], style="Heading3", bold=True, size=26))
        elif s.startswith("## "):
            body.append(_docx_para(s[3:], style="Heading2", bold=True, size=30))
        elif s.startswith("# "):
            body.append(_docx_para(s[2:], style="Heading1", bold=True, size=34))
        elif re.match(r"^[-*•]\s+", s):
            body.append(_docx_para("•  " + re.sub(r"^[-*•]\s+", "", s)))
        elif re.match(r"^\d+[.)]\s+", s):
            body.append(_docx_para(s))
        else:
            body.append(_docx_para(s))
    if not body:
        body.append(_docx_para(""))

    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body)}"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:bottom="1134" w:left="1134" w:right="1134"/></w:sectPr>'
        "</w:body></w:document>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
        '<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>'
        + "".join(
            f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{sid}"/>'
            f'<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/></w:pPr>'
            f'<w:rPr><w:b/><w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/></w:rPr></w:style>'
            for sid, sz in (("Title", 36), ("Heading1", 34), ("Heading2", 30), ("Heading3", 26))
        )
        + "</w:styles>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)
        zf.writestr("word/styles.xml", styles)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
    return buf.getvalue()


# ---------------------------------------------------------------- xlsx ----
def parse_rows(content: str, rows_json: str = "") -> list[list[Any]]:
    if rows_json and str(rows_json).strip():
        data = json.loads(rows_json)
        if isinstance(data, list) and data and all(isinstance(r, (list, tuple)) for r in data):
            return [list(r) for r in data]
        if isinstance(data, list) and data and all(isinstance(r, dict) for r in data):
            headers = list(data[0].keys())
            return [headers] + [[r.get(h, "") for h in headers] for r in data]
        raise ValueError("rows_json لازم تكون مصفوفة صفوف، مثال: [[\"الاسم\",\"العمر\"],[\"أحمد\",30]]")
    text = (content or "").strip()
    if not text:
        return [[""]]
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines and all(_is_table_row(ln) for ln in lines):
        return [_table_cells(ln) for ln in lines if not _is_separator_row(ln)]
    delimiter = "\t" if "\t" in text else (";" if text.count(";") > text.count(",") else ",")
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _col_letter(idx: int) -> str:
    out = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        out = chr(65 + rem) + out
    return out


def _cell_xml(ref: str, value: Any, header: bool) -> str:
    style = ' s="1"' if header else ""
    if isinstance(value, bool) or value is None:
        value = "" if value is None else str(value)
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{style}><v>{value}</v></c>'
    s = str(value).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return f'<c r="{ref}"{style}><v>{s}</v></c>'
    return f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{xml_escape(s)}</t></is></c>'


def build_xlsx(title: str, rows: list[list[Any]]) -> bytes:
    rows = rows or [[""]]
    cols = max((len(r) for r in rows), default=1)
    widths = []
    for ci in range(cols):
        longest = max((len(str(r[ci])) for r in rows if ci < len(r)), default=8)
        widths.append(min(48, max(12, longest + 4)))
    cols_xml = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths)
    )
    rows_xml = []
    for ri, row in enumerate(rows):
        cells = "".join(
            _cell_xml(f"{_col_letter(ci)}{ri + 1}", row[ci] if ci < len(row) else "", header=(ri == 0))
            for ci in range(cols)
        )
        rows_xml.append(f'<row r="{ri + 1}">{cells}</row>')
    rtl = any(has_arabic(str(c)) for r in rows for c in r)
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetViews><sheetView workbookViewId="0"{" rightToLeft=\"1\"" if rtl else ""}>'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{cols_xml}</cols><sheetData>{''.join(rows_xml)}</sheetData></worksheet>"
    )
    sheet_name = xml_escape(re.sub(r"[\[\]:*?/\\]", " ", title or "Sheet1").strip()[:31] or "Sheet1")
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Arial"/></font>'
        '<font><b/><sz val="11"/><name val="Arial"/><color rgb="FFFFFFFF"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/></patternFill></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" applyFont="1" applyFill="1"/></cellXfs>'
        "</styleSheet>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("xl/styles.xml", styles)
    return buf.getvalue()


# ----------------------------------------------------------------- pdf ----
def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(title: str, content: str) -> tuple[bytes, str | None]:
    """Minimal multi-page PDF (Helvetica/WinAnsi). Arabic has no glyphs in
    the built-in font, so Arabic lines are replaced by a clear note and a
    warning is returned — the caller should offer docx instead."""
    warning = None
    raw_lines: list[tuple[str, int]] = []  # (text, font size)
    if title.strip():
        raw_lines.append((title.strip(), 18))
        raw_lines.append(("", 12))
    arabic_lines = 0
    for line in (content or "").splitlines():
        s = re.sub(r"^#{1,3}\s+", "", line.strip())
        s = s.replace("**", "")
        if has_arabic(s):
            arabic_lines += 1
            # Keep any Latin/number fragments, drop Arabic glyphs we cannot draw.
            s = _ARABIC_RE.sub("", s).strip(" -|")
            if not s:
                continue
        raw_lines.append((s, 12))
    if arabic_lines:
        warning = (
            "الـ PDF البسيط ده ما بيدعمش حروف عربي (خط مدمج لاتيني بس)، "
            "فالنص العربي ما ظهرش فيه. للعربي استخدم docx — بيطلع مظبوط RTL."
        )
        raw_lines = [
            ("NOTE: This simple PDF cannot render Arabic text.", 12),
            ("For Arabic documents please use the .docx version (full RTL support).", 12),
            ("", 12),
        ] + raw_lines

    # Wrap to ~95 chars at 12pt, paginate ~46 lines/page.
    wrapped: list[tuple[str, int]] = []
    for text, size in raw_lines:
        if not text:
            wrapped.append(("", size))
            continue
        limit = 60 if size >= 18 else 95
        words, cur = text.split(), ""
        for w in words:
            if len(cur) + len(w) + 1 > limit and cur:
                wrapped.append((cur, size))
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        wrapped.append((cur, size))
    pages = [wrapped[i : i + 46] for i in range(0, max(len(wrapped), 1), 46)] or [[("", 12)]]

    objects: list[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)  # 1-based object number

    font_id = 3 + len(pages) * 2  # catalog=1, pages=2, then page/content pairs, font last-ish
    page_ids = []
    content_ids = []
    # Reserve: 1 catalog, 2 pages tree; page/content pairs follow; font after.
    for idx, page_lines in enumerate(pages):
        page_id = 3 + idx * 2
        content_id = page_id + 1
        page_ids.append(page_id)
        content_ids.append(content_id)
    font_id = 3 + len(pages) * 2

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    for page_lines, _pid, content_id in zip(pages, page_ids, content_ids):
        add(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
            ).encode()
        )
        stream_lines = ["BT", "50 790 Td"]
        y_step = 0
        for text, size in page_lines:
            stream_lines.append(f"0 {-y_step} Td" if y_step else "0 0 Td")
            y_step = 22 if size >= 18 else 16
            if text:
                encoded = _pdf_escape(text.encode("latin-1", errors="replace").decode("latin-1"))
                stream_lines.append(f"/F1 {size} Tf ({encoded}) Tj")
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode("latin-1", errors="replace")
        add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for num, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{num} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return out.getvalue(), warning


# -------------------------------------------------------------- facade ----
def create_document_bytes(
    fmt: str, title: str, content: str = "", rows_json: str = ""
) -> tuple[bytes, str | None]:
    fmt = (fmt or "docx").strip().lower().lstrip(".")
    if fmt == "word":
        fmt = "docx"
    if fmt in {"excel", "xls"}:
        fmt = "xlsx"
    if fmt == "markdown":
        fmt = "md"
    if fmt not in FORMATS:
        raise ValueError(f"صيغة غير مدعومة: {fmt}. المدعوم: docx, xlsx, pdf, md, txt")
    if fmt == "docx":
        return build_docx(title, content), None
    if fmt == "xlsx":
        return build_xlsx(title, parse_rows(content, rows_json)), None
    if fmt == "pdf":
        return build_pdf(title, content)
    text = (f"# {title.strip()}\n\n" if title.strip() and fmt == "md" else "") + (content or "")
    if fmt == "txt" and title.strip():
        text = f"{title.strip()}\n\n{content or ''}"
    return text.encode("utf-8"), None
