"""Markdown, safe offline HTML, DOCX, TXT, and PDF markup converters."""

from __future__ import annotations

from html.parser import HTMLParser
from io import BytesIO
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from markdown_it import MarkdownIt
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    HRFlowable,
    Paragraph as RLParagraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table as RLTable,
    TableStyle,
)

from converters.text import (
    _localname,
    contains_devanagari,
    register_devanagari_font,
    register_unicode_font,
)

MIME_MD = "text/markdown; charset=utf-8"
MIME_HTML = "text/html; charset=utf-8"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_PDF = "application/pdf"


def _escape_xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _new_md_parser() -> MarkdownIt:
    # html=False ensures raw untrusted HTML tags inside Markdown are escaped.
    return MarkdownIt("commonmark", {"html": False, "breaks": False}).enable(
        ["table", "strikethrough"]
    )


def txt_to_markdown(file_bytes: bytes) -> bytes:
    """Convert UTF-8 plain text into clean Markdown preserving paragraph breaks."""
    raw = file_bytes.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    lines = raw.split("\n")
    out: list[str] = []
    for line in lines:
        stripped = line.rstrip()
        if not stripped:
            out.append("")
            continue
        # Escape leading characters that would accidentally trigger Markdown syntax
        if stripped.startswith(("#", ">", "- ", "* ", "+ ")):
            out.append("\\" + stripped)
        else:
            out.append(stripped)
    return ("\n".join(out).rstrip() + "\n").encode("utf-8")


def markdown_to_html(file_bytes: bytes, title: str = "Document") -> bytes:
    """Render Markdown into a self-contained, offline-safe HTML5 document."""
    text = file_bytes.decode("utf-8-sig", errors="replace")
    body = _new_md_parser().render(text)
    safe_title = _escape_xml(title[:100] or "Document")
    doc = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline';\">\n"
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{safe_title}</title>\n"
        "  <style>\n"
        "    body{font-family:system-ui,-apple-system,sans-serif;max-width:820px;"
        "margin:2rem auto;padding:0 1.2rem;line-height:1.6;color:#111827;}\n"
        "    pre,code{font-family:ui-monospace,Consolas,monospace;background:#f3f4f6;"
        "border-radius:4px;}\n"
        "    code{padding:0.15em 0.35em;}pre{padding:0.9rem;overflow-x:auto;}\n"
        "    blockquote{border-left:4px solid #cbd5e1;margin:1rem 0;padding:0.2rem 1rem;"
        "color:#475569;}\n"
        "    table{border-collapse:collapse;width:100%;margin:1rem 0;}\n"
        "    th,td{border:1px solid #cbd5e1;padding:0.45rem 0.65rem;text-align:left;}\n"
        "    th{background:#f1f5f9;}\n"
        "  </style>\n"
        "</head>\n"
        f"<body>\n{body}\n</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _extract_inline_runs(inline_token: Any) -> list[tuple[str, bool, bool, bool]]:
    """Parse markdown-it inline children into (text, bold, italic, code) tuples."""
    runs: list[tuple[str, bool, bool, bool]] = []
    bold = False
    italic = False
    children = getattr(inline_token, "children", None) or []
    for child in children:
        t = child.type
        if t == "strong_open":
            bold = True
        elif t == "strong_close":
            bold = False
        elif t == "em_open":
            italic = True
        elif t == "em_close":
            italic = False
        elif t == "code_inline":
            runs.append((child.content, bold, italic, True))
        elif t in ("softbreak", "hardbreak"):
            runs.append(("\n", False, False, False))
        elif t == "text":
            runs.append((child.content, bold, italic, False))
    return runs


def markdown_to_docx(file_bytes: bytes) -> bytes:
    """Convert Markdown AST into a styled DOCX (headings, emphasis, lists, tables, code)."""
    text = file_bytes.decode("utf-8-sig", errors="replace")
    tokens = _new_md_parser().parse(text)
    doc = Document()

    i = 0
    list_stack: list[str] = []
    in_blockquote = False
    in_table = False
    table_rows: list[list[str]] = []
    cur_row: list[str] = []
    cur_cell: list[str] = []

    def _add_runs(para: Any, inline_tok: Any) -> None:
        for seg, is_b, is_i, is_c in _extract_inline_runs(inline_tok):
            run = para.add_run(seg)
            run.bold = is_b
            run.italic = is_i
            if is_c:
                run.font.name = "Courier New"

    while i < len(tokens):
        tok = tokens[i]
        t = tok.type
        if t == "heading_open":
            level = min(4, max(1, int(tok.tag[1])))
            inline_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            heading_text = inline_tok.content if inline_tok else ""
            doc.add_heading(heading_text, level=level)
            i += 3
            continue
        if t == "bullet_list_open":
            list_stack.append("bullet")
        elif t == "ordered_list_open":
            list_stack.append("ordered")
        elif t in ("bullet_list_close", "ordered_list_close"):
            if list_stack:
                list_stack.pop()
        elif t == "blockquote_open":
            in_blockquote = True
        elif t == "blockquote_close":
            in_blockquote = False
        elif t in ("fence", "code_block"):
            p = doc.add_paragraph()
            run = p.add_run(tok.content.rstrip("\n"))
            run.font.name = "Courier New"
            run.font.size = Pt(9.5)
        elif t == "hr":
            doc.add_paragraph("_" * 40)
        elif t == "table_open":
            in_table = True
            table_rows = []
        elif t == "tr_open" and in_table:
            cur_row = []
        elif t in ("th_open", "td_open") and in_table:
            cur_cell = []
        elif t == "inline" and in_table:
            cur_cell.append(tok.content)
        elif t in ("th_close", "td_close") and in_table:
            cur_row.append(" ".join(cur_cell).strip())
        elif t == "tr_close" and in_table:
            table_rows.append(cur_row)
        elif t == "table_close":
            in_table = False
            if table_rows:
                cols = max(len(r) for r in table_rows)
                tbl = doc.add_table(rows=len(table_rows), cols=cols)
                tbl.style = "Table Grid"
                for r_idx, row_data in enumerate(table_rows):
                    for c_idx in range(cols):
                        val = row_data[c_idx] if c_idx < len(row_data) else ""
                        tbl.rows[r_idx].cells[c_idx].text = val
        elif t == "paragraph_open":
            inline_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            if list_stack:
                style = "List Bullet" if list_stack[-1] == "bullet" else "List Number"
                p = doc.add_paragraph(style=style)
            elif in_blockquote:
                p = doc.add_paragraph(
                    style="Intense Quote" if "Intense Quote" in doc.styles else None
                )
            else:
                p = doc.add_paragraph()
            if inline_tok is not None:
                _add_runs(p, inline_tok)
            i += 3
            continue
        i += 1

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _inline_tokens_to_rl_markup(inline_tok: Any) -> str:
    parts: list[str] = []
    for seg, is_b, is_i, is_c in _extract_inline_runs(inline_tok):
        esc = _escape_xml(seg).replace("\n", "<br/>")
        if is_c:
            esc = f'<font name="Courier">{esc}</font>'
        if is_b:
            esc = f"<b>{esc}</b>"
        if is_i:
            esc = f"<i>{esc}</i>"
        parts.append(esc)
    return "".join(parts)


class _SafeOfflineHTMLParser(HTMLParser):
    """Strict allowlist HTML parser blocking scripts, styles, iframes, and remote loads."""

    _SKIP_TAGS = frozenset(
        {"script", "style", "head", "iframe", "object", "embed", "svg", "noscript"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, Any]] = []
        self._skip_depth = 0
        self._buf: list[str] = []
        self._cur_block: str | None = None
        self._bold = 0
        self._italic = 0
        self._code = 0
        self._list_kind: list[str] = []
        self._table_rows: list[list[str]] = []
        self._cur_row: list[str] | None = None
        self._in_cell = False
        self._cell_buf: list[str] = []

    def _flush_block(self) -> None:
        text = "".join(self._buf).strip()
        if text:
            self.blocks.append((self._cur_block or "p", text))
        self._buf = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "pre"):
            self._flush_block()
            self._cur_block = t
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            elif self._cur_block == "pre":
                self._buf.append("\n")
            else:
                self._buf.append("<br/>")
        elif t == "hr":
            self._flush_block()
            self.blocks.append(("hr", ""))
        elif t in ("ul", "ol"):
            self._flush_block()
            self._list_kind.append(t)
        elif t == "li":
            self._flush_block()
            self._cur_block = (
                "li_ol"
                if (self._list_kind and self._list_kind[-1] == "ol")
                else "li_ul"
            )
        elif t in ("b", "strong"):
            self._bold += 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append("<b>")
        elif t in ("i", "em"):
            self._italic += 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append("<i>")
        elif t == "code":
            self._code += 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append('<font name="Courier">')
        elif t == "table":
            self._flush_block()
            self._table_rows = []
        elif t == "tr":
            self._cur_row = []
        elif t in ("th", "td"):
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("b", "strong") and self._bold > 0:
            self._bold -= 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append("</b>")
        elif t in ("i", "em") and self._italic > 0:
            self._italic -= 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append("</i>")
        elif t == "code" and self._code > 0:
            self._code -= 1
            if not self._in_cell and self._cur_block != "pre":
                self._buf.append("</font>")
        elif t in ("th", "td") and self._in_cell:
            self._in_cell = False
            if self._cur_row is not None:
                self._cur_row.append("".join(self._cell_buf).strip())
        elif t == "tr" and self._cur_row is not None:
            self._table_rows.append(self._cur_row)
            self._cur_row = None
        elif t == "table":
            if self._table_rows:
                self.blocks.append(("table", self._table_rows))
            self._table_rows = []
        elif t in ("ul", "ol"):
            self._flush_block()
            if self._list_kind:
                self._list_kind.pop()
            self._cur_block = None
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "pre", "li"):
            self._flush_block()
            self._cur_block = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_cell:
            self._cell_buf.append(data)
        elif self._cur_block == "pre":
            self._buf.append(data)
        else:
            self._buf.append(_escape_xml(data))

    def finalize(self) -> list[tuple[str, Any]]:
        self._flush_block()
        return self.blocks


def _render_blocks_to_pdf(blocks: list[tuple[str, Any]], raw_text_sample: str) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=48,
        rightMargin=48,
        topMargin=48,
        bottomMargin=48,
    )
    styles = getSampleStyleSheet()
    unicode_font = register_unicode_font()
    deva_font = (
        register_devanagari_font() if contains_devanagari(raw_text_sample) else None
    )

    def _font_for(txt: str) -> str:
        return deva_font if (deva_font and contains_devanagari(txt)) else unicode_font

    body_style = ParagraphStyle(
        "MDBody",
        parent=styles["Normal"],
        fontName=unicode_font,
        fontSize=10.5,
        leading=15,
        spaceAfter=7,
    )
    quote_style = ParagraphStyle(
        "MDQuote",
        parent=body_style,
        leftIndent=16,
        textColor=colors.HexColor("#475569"),
    )
    code_style = ParagraphStyle(
        "MDCode",
        parent=styles["Code"],
        fontName="Courier",
        fontSize=8.5,
        leading=11.5,
        backColor=colors.HexColor("#f3f4f6"),
        leftIndent=6,
        rightIndent=6,
        spaceBefore=4,
        spaceAfter=8,
    )
    heading_sizes = {"h1": 20, "h2": 16, "h3": 13.5, "h4": 12, "h5": 11, "h6": 10.5}
    story: list[Any] = []
    ol_counter = 0

    for kind, content in blocks:
        if kind != "li_ol":
            ol_counter = 0
        if kind == "hr":
            story.append(Spacer(1, 6))
            story.append(
                HRFlowable(
                    width="100%", thickness=0.8, color=colors.HexColor("#cbd5e1")
                )
            )
            story.append(Spacer(1, 8))
        elif kind == "pre":
            story.append(Preformatted(str(content), code_style))
        elif kind == "table":
            rows: list[list[str]] = content
            cols = max(1, max(len(r) for r in rows))
            col_w = (letter[0] - 96) / cols
            tdata = [
                [
                    RLParagraph(
                        _escape_xml(r[c] if c < len(r) else ""),
                        ParagraphStyle(
                            "TBLCell",
                            parent=body_style,
                            fontSize=9,
                            leading=12,
                            spaceAfter=0,
                            fontName=_font_for(r[c] if c < len(r) else ""),
                        ),
                    )
                    for c in range(cols)
                ]
                for r in rows
            ]
            tbl = RLTable(tdata, colWidths=[col_w] * cols, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(tbl)
            story.append(Spacer(1, 10))
        elif kind in heading_sizes:
            h_style = ParagraphStyle(
                f"H_{kind}",
                parent=body_style,
                fontName=_font_for(str(content)),
                fontSize=heading_sizes[kind],
                leading=heading_sizes[kind] * 1.25,
                spaceBefore=10,
                spaceAfter=6,
            )
            story.append(RLParagraph(f"<b>{content}</b>", h_style))
        elif kind == "blockquote":
            q_style = ParagraphStyle(
                "Q", parent=quote_style, fontName=_font_for(str(content))
            )
            story.append(RLParagraph(str(content), q_style))
        elif kind == "li_ul":
            l_style = ParagraphStyle(
                "UL",
                parent=body_style,
                leftIndent=16,
                spaceAfter=3,
                fontName=_font_for(str(content)),
            )
            story.append(RLParagraph(f"&bull; {content}", l_style))
        elif kind == "li_ol":
            ol_counter += 1
            l_style = ParagraphStyle(
                "OL",
                parent=body_style,
                leftIndent=16,
                spaceAfter=3,
                fontName=_font_for(str(content)),
            )
            story.append(RLParagraph(f"{ol_counter}. {content}", l_style))
        else:
            p_style = ParagraphStyle(
                "P", parent=body_style, fontName=_font_for(str(content))
            )
            story.append(RLParagraph(str(content), p_style))

    if not story:
        story.append(RLParagraph("", body_style))
    doc.build(story)
    return buf.getvalue()


def html_to_pdf(file_bytes: bytes) -> bytes:
    """Render HTML to PDF offline using a strict allowlist parser (no JS/network)."""
    html_text = file_bytes.decode("utf-8-sig", errors="replace")
    parser = _SafeOfflineHTMLParser()
    parser.feed(html_text)
    parser.close()
    blocks = parser.finalize()
    return _render_blocks_to_pdf(blocks, html_text[:20000])


def markdown_to_pdf(file_bytes: bytes) -> bytes:
    """Render Markdown directly to PDF offline via markdown-it-py AST + ReportLab."""
    text = file_bytes.decode("utf-8-sig", errors="replace")
    tokens = _new_md_parser().parse(text)
    blocks: list[tuple[str, Any]] = []
    list_stack: list[str] = []
    in_quote = False
    in_table = False
    table_rows: list[list[str]] = []
    cur_row: list[str] = []
    cur_cell: list[str] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        t = tok.type
        if t == "heading_open":
            inline_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            blocks.append(
                (tok.tag, _inline_tokens_to_rl_markup(inline_tok) if inline_tok else "")
            )
            i += 3
            continue
        if t == "bullet_list_open":
            list_stack.append("ul")
        elif t == "ordered_list_open":
            list_stack.append("ol")
        elif t in ("bullet_list_close", "ordered_list_close"):
            if list_stack:
                list_stack.pop()
        elif t == "blockquote_open":
            in_quote = True
        elif t == "blockquote_close":
            in_quote = False
        elif t in ("fence", "code_block"):
            blocks.append(("pre", tok.content.rstrip("\n")))
        elif t == "hr":
            blocks.append(("hr", ""))
        elif t == "table_open":
            in_table = True
            table_rows = []
        elif t == "tr_open" and in_table:
            cur_row = []
        elif t in ("th_open", "td_open") and in_table:
            cur_cell = []
        elif t == "inline" and in_table:
            cur_cell.append(tok.content)
        elif t in ("th_close", "td_close") and in_table:
            cur_row.append(" ".join(cur_cell).strip())
        elif t == "tr_close" and in_table:
            table_rows.append(cur_row)
        elif t == "table_close":
            in_table = False
            if table_rows:
                blocks.append(("table", table_rows))
        elif t == "paragraph_open":
            inline_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            markup = _inline_tokens_to_rl_markup(inline_tok) if inline_tok else ""
            if list_stack:
                blocks.append(("li_ol" if list_stack[-1] == "ol" else "li_ul", markup))
            elif in_quote:
                blocks.append(("blockquote", markup))
            else:
                blocks.append(("p", markup))
            i += 3
            continue
        i += 1

    return _render_blocks_to_pdf(blocks, text[:20000])


def _docx_runs_to_md(para: Paragraph) -> str:
    parts: list[str] = []
    for run in para.runs:
        txt = run.text
        if not txt:
            continue
        is_code = (run.font.name or "").lower() in (
            "courier new",
            "consolas",
            "monospace",
        )
        if is_code:
            parts.append(f"`{txt}`")
        elif run.bold and run.italic:
            parts.append(f"***{txt}***")
        elif run.bold:
            parts.append(f"**{txt}**")
        elif run.italic:
            parts.append(f"*{txt}*")
        else:
            parts.append(txt)
    return "".join(parts) if parts else para.text


def docx_to_markdown(file_bytes: bytes) -> bytes:
    """Convert DOCX paragraphs, headings, emphasis, lists, and tables to Markdown."""
    doc = Document(BytesIO(file_bytes))
    blocks: list[str] = []
    body = doc.element.body
    for child in body:
        lname = _localname(child.tag)
        if lname == "p":
            para = Paragraph(child, doc)
            text = _docx_runs_to_md(para).strip()
            if not text:
                continue
            style_name = (
                (para.style.name or "").lower() if para.style is not None else ""
            )
            if style_name.startswith("heading "):
                try:
                    lvl = min(6, max(1, int(style_name.split()[1])))
                except ValueError:
                    lvl = 1
                blocks.append(f"{'#' * lvl} {para.text.strip()}")
            elif "list bullet" in style_name:
                blocks.append(f"- {text}")
            elif "list number" in style_name:
                blocks.append(f"1. {text}")
            else:
                p_pr = para._p.find(qn("w:pPr"))
                if p_pr is not None and p_pr.find(qn("w:numPr")) is not None:
                    blocks.append(f"- {text}")
                else:
                    blocks.append(text)
        elif lname == "tbl":
            tbl = Table(child, doc)
            rows = [
                [c.text.replace("\n", " ").replace("|", "\\|").strip() for c in r.cells]
                for r in tbl.rows
            ]
            if rows:
                cols = max(len(r) for r in rows)
                padded = [r + [""] * (cols - len(r)) for r in rows]
                md_lines = [
                    "| " + " | ".join(padded[0]) + " |",
                    "| " + " | ".join(["---"] * cols) + " |",
                ]
                for r in padded[1:]:
                    md_lines.append("| " + " | ".join(r) + " |")
                blocks.append("\n".join(md_lines))
    return ("\n\n".join(blocks).rstrip() + "\n").encode("utf-8")


def _wrap_safe_html_doc(body_html: str, title: str = "Document") -> bytes:
    safe_title = _escape_xml((title or "Document")[:100])
    doc = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline';\">\n"
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{safe_title}</title>\n"
        "  <style>\n"
        "    body{font-family:system-ui,-apple-system,sans-serif;max-width:820px;"
        "margin:2rem auto;padding:0 1.2rem;line-height:1.6;color:#111827;}\n"
        "    pre,code{font-family:ui-monospace,Consolas,monospace;background:#f3f4f6;"
        "border-radius:4px;}\n"
        "    code{padding:0.15em 0.35em;}pre{padding:0.9rem;overflow-x:auto;}\n"
        "    blockquote{border-left:4px solid #cbd5e1;margin:1rem 0;padding:0.2rem 1rem;"
        "color:#475569;}\n"
        "    table{border-collapse:collapse;width:100%;margin:1rem 0;}\n"
        "    th,td{border:1px solid #cbd5e1;padding:0.45rem 0.65rem;text-align:left;}\n"
        "    th{background:#f1f5f9;}\n"
        "  </style>\n"
        "</head>\n"
        f"<body>\n{body_html}\n</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def txt_to_html(file_bytes: bytes, title: str = "Document") -> bytes:
    """Convert UTF-8 plain text to an escaped, offline-safe HTML5 document."""
    raw = file_bytes.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    paragraphs = [p.strip() for p in raw.split("\n\n") if p.strip()]
    body = "\n".join(
        f"<p>{_escape_xml(p).replace(chr(10), '<br/>')}</p>" for p in paragraphs
    )
    return _wrap_safe_html_doc(body, title=title)


class _SafeHTMLToMarkdownParser(HTMLParser):
    """Offline allowlist HTML -> Markdown converter stripping scripts/styles/frames."""

    _SKIP_TAGS = frozenset(
        {"script", "style", "head", "iframe", "object", "embed", "svg", "noscript"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._skip_depth = 0
        self._buf: list[str] = []
        self._block_tag: str | None = None
        self._list_stack: list[str] = []
        self._in_cell = False
        self._table_rows: list[list[str]] = []
        self._cur_row: list[str] | None = None
        self._cell_buf: list[str] = []

    def _flush(self) -> None:
        raw = "".join(self._buf)
        self._buf = []
        if self._block_tag == "pre":
            cleaned = raw.rstrip("\n")
            if cleaned:
                self.blocks.append(f"```\n{cleaned}\n```")
            return
        text = " ".join(raw.split()).strip()
        if not text:
            return
        tag = self._block_tag or "p"
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.blocks.append(f"{'#' * int(tag[1])} {text}")
        elif tag == "blockquote":
            self.blocks.append(f"> {text}")
        elif tag == "li":
            prefix = (
                "1. " if (self._list_stack and self._list_stack[-1] == "ol") else "- "
            )
            self.blocks.append(f"{prefix}{text}")
        else:
            self.blocks.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "pre", "li"):
            self._flush()
            self._block_tag = t
        elif t in ("ul", "ol"):
            self._flush()
            self._list_stack.append(t)
        elif t == "hr":
            self._flush()
            self.blocks.append("---")
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            else:
                self._buf.append("\n" if self._block_tag == "pre" else " ")
        elif t in ("strong", "b") and not self._in_cell and self._block_tag != "pre":
            self._buf.append("**")
        elif t in ("em", "i") and not self._in_cell and self._block_tag != "pre":
            self._buf.append("*")
        elif t == "code" and not self._in_cell and self._block_tag != "pre":
            self._buf.append("`")
        elif t == "table":
            self._flush()
            self._table_rows = []
        elif t == "tr":
            self._cur_row = []
        elif t in ("th", "td"):
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("strong", "b") and not self._in_cell and self._block_tag != "pre":
            self._buf.append("**")
        elif t in ("em", "i") and not self._in_cell and self._block_tag != "pre":
            self._buf.append("*")
        elif t == "code" and not self._in_cell and self._block_tag != "pre":
            self._buf.append("`")
        elif t in ("th", "td") and self._in_cell:
            self._in_cell = False
            if self._cur_row is not None:
                cell = " ".join("".join(self._cell_buf).split()).replace("|", "\\|")
                self._cur_row.append(cell)
        elif t == "tr" and self._cur_row is not None:
            self._table_rows.append(self._cur_row)
            self._cur_row = None
        elif t == "table":
            if self._table_rows:
                cols = max(len(r) for r in self._table_rows)
                padded = [r + [""] * (cols - len(r)) for r in self._table_rows]
                lines = [
                    "| " + " | ".join(padded[0]) + " |",
                    "| " + " | ".join(["---"] * cols) + " |",
                ]
                for row in padded[1:]:
                    lines.append("| " + " | ".join(row) + " |")
                self.blocks.append("\n".join(lines))
            self._table_rows = []
        elif t in ("ul", "ol"):
            self._flush()
            if self._list_stack:
                self._list_stack.pop()
            self._block_tag = None
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "pre", "li"):
            self._flush()
            self._block_tag = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_cell:
            self._cell_buf.append(data)
        else:
            self._buf.append(data)

    def to_markdown(self) -> str:
        self._flush()
        return ("\n\n".join(self.blocks).rstrip() + "\n") if self.blocks else ""


def html_to_markdown(file_bytes: bytes) -> bytes:
    """Convert HTML safely offline into clean Markdown."""
    html_text = file_bytes.decode("utf-8-sig", errors="replace")
    parser = _SafeHTMLToMarkdownParser()
    parser.feed(html_text)
    parser.close()
    return parser.to_markdown().encode("utf-8")


def html_to_txt(file_bytes: bytes) -> bytes:
    """Extract clean readable plain text from HTML offline (strips scripts/styles)."""
    html_text = file_bytes.decode("utf-8-sig", errors="replace")
    parser = _SafeOfflineHTMLParser()
    parser.feed(html_text)
    parser.close()
    blocks = parser.finalize()
    lines: list[str] = []
    for kind, content in blocks:
        if kind == "hr":
            lines.append("-" * 32)
        elif kind == "table":
            for row in content:
                lines.append(" | ".join(str(cell) for cell in row))
        else:
            # Remove minimal inline ReportLab XML tags produced by _SafeOfflineHTMLParser
            plain = (
                str(content)
                .replace("<br/>", "\n")
                .replace("<b>", "")
                .replace("</b>", "")
                .replace("<i>", "")
                .replace("</i>", "")
                .replace('<font name="Courier">', "")
                .replace("</font>", "")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
                .replace("&amp;", "&")
            )
            lines.append(plain)
    return ("\n\n".join(lines).rstrip() + "\n").encode("utf-8")


def docx_to_html(file_bytes: bytes, title: str = "Document") -> bytes:
    """Convert DOCX paragraphs, headings, lists, and tables to offline-safe HTML5."""
    md_bytes = docx_to_markdown(file_bytes)
    return markdown_to_html(md_bytes, title=title)


def pptx_to_markdown(file_bytes: bytes) -> bytes:
    """Convert PPTX slides, headings, bullets, and tables into structured Markdown."""
    from pptx import Presentation

    prs = Presentation(BytesIO(file_bytes))
    sections: list[str] = []
    for idx, slide in enumerate(prs.slides, 1):
        parts: list[str] = []
        title_shape = slide.shapes.title
        title_text = (
            title_shape.text.strip()
            if title_shape is not None and title_shape.has_text_frame
            else f"Slide {idx}"
        )
        parts.append(f"## {idx}. {title_text}")
        for shape in slide.shapes:
            if shape is title_shape:
                continue
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    line = para.text.strip()
                    if line:
                        parts.append(f"- {line}")
            elif shape.has_table:
                rows = [
                    [
                        c.text.replace("\n", " ").replace("|", "\\|").strip()
                        for c in r.cells
                    ]
                    for r in shape.table.rows
                ]
                if rows:
                    cols = max(len(r) for r in rows)
                    padded = [r + [""] * (cols - len(r)) for r in rows]
                    tbl_lines = [
                        "| " + " | ".join(padded[0]) + " |",
                        "| " + " | ".join(["---"] * cols) + " |",
                    ]
                    for r in padded[1:]:
                        tbl_lines.append("| " + " | ".join(r) + " |")
                    parts.append("\n".join(tbl_lines))
        sections.append("\n\n".join(parts))
    return ("\n\n---\n\n".join(sections).rstrip() + "\n").encode("utf-8")


def pdf_to_markdown(file_bytes: bytes) -> bytes:
    """Convert PDF text (with OCR fallback for scans) into structured Markdown."""
    from converters.text import extract_text

    extracted = extract_text(file_bytes, "pdf")
    return txt_to_markdown(extracted.encode("utf-8"))
