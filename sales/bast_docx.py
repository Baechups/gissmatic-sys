"""BAST jasa project sebagai dokumen Word (v1.10.55) — isi sama dengan PDF (ptx_berita_acara.html), bisa diedit sendiri."""
from io import BytesIO

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt

from core.letterhead import letterhead_files

DOTS = "(" + " " * 40 + ")"


def _run(p, text, bold=False, underline=False):
    r = p.add_run(text)
    r.bold, r.underline = bold, underline
    return r


def _para(doc, align=None, before=0, after=0, indent=None, spacing=1.5):
    p = doc.add_paragraph()
    f = p.paragraph_format
    f.space_before, f.space_after, f.line_spacing = Pt(before), Pt(after), spacing
    if align is not None:
        p.alignment = align
    if indent is not None:
        f.first_line_indent = indent
    return p


def build(sale, co, ba_number, ba_city, signer_name, signer_title):
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Times New Roman", Pt(12)
    sec = doc.sections[0]                                   # F4 seperti PDF (215 × 330 mm)
    sec.page_width, sec.page_height = Mm(215), Mm(330)
    sec.top_margin, sec.bottom_margin, sec.left_margin, sec.right_margin = Mm(40), Mm(26), Mm(14), Mm(14)
    sec.header_distance, sec.footer_distance = Mm(8), Mm(6)
    width = sec.page_width - sec.left_margin - sec.right_margin
    files = letterhead_files()
    for part, key in ((sec.header, "kop_header"), (sec.footer, "kop_footer")):
        if files[key]:
            part.paragraphs[0].add_run().add_picture(str(files[key]), width=width)

    cust = sale.customer_name.upper()
    p = _para(doc, WD_ALIGN_PARAGRAPH.CENTER, before=28)
    _run(p, "B E R I T A   A C A R A", bold=True, underline=True)       # judul berspasi seperti PDF
    _run(_para(doc, WD_ALIGN_PARAGRAPH.CENTER, after=45), f"No. : {ba_number}", bold=True)

    p = _para(doc, WD_ALIGN_PARAGRAPH.JUSTIFY, after=14, indent=Mm(12))
    _run(p, "Telah diselesaikan Pekerjaan ")
    _run(p, f'"{sale.project_title}"', bold=True)
    _run(p, " sesuai dengan ")
    _run(p, f"PO {cust}", bold=True)
    if sale.customer_po:
        _run(p, " dengan ")
        _run(p, f"No PO : {sale.customer_po}.", bold=True)
    else:
        _run(p, ".")
    p = _para(doc, WD_ALIGN_PARAGRAPH.JUSTIFY, after=14, indent=Mm(12))
    _run(p, f"Kami, {co.name} telah menyelesaikan pekerjaan tersebut diatas dengan baik. Demikian Berita Acara ini "
            "dibuat untuk melengkapi keperluan administrasi.")

    _run(_para(doc, before=70), f"{ba_city}, ....................................")

    # baris 1 = pihak, baris 2 = nama → nama kiri & kanan tetap sejajar walau nama pelanggan 2 baris
    t = doc.add_table(rows=2, cols=2)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    sides = (("Diserahkan Oleh :", co.name, f"({signer_name})" if signer_name else DOTS, signer_title),
             ("Disetujui oleh :", cust, DOTS, ""))
    for col, (label, org, name, title) in enumerate(sides):
        top, bottom = t.cell(0, col), t.cell(1, col)
        top.width = bottom.width = width // 2
        p = top.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(40)
        p.add_run(label)
        p.add_run().add_break()
        _run(p, org, bold=True)
        q = bottom.paragraphs[0]
        q.alignment = WD_ALIGN_PARAGRAPH.CENTER
        q.paragraph_format.space_before = Pt(62)
        _run(q, name, underline=True)
        if title:
            q.add_run().add_break()
            q.add_run(title)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
