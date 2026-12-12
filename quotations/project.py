"""Penawaran project: material + jasa/engineering, sama seperti Excel kalkulasi project.

  @Price baris = harga dasar × kurs (bila EUR) × FP          FP = level P (Up/P/Minus default atas) atau faktor manual
  Material / Jasa (hitungan) = jumlah total baris per bagian
  Usulan harga dicetak = (hitungan × (1 + SF%)) dibulatkan ke atas kelipatan "Bulatkan ke"; boleh diganti manual
  Surat hanya mencetak total Material / Jasa / Grand Total (kecuali "Cetak harga per baris" dicentang).
Nomor memakai urutan QTT yang sama dengan penawaran barang (kind = project).
"""
from decimal import ROUND_CEILING, Decimal

from core.exceptions import BusinessError
from core.models import CompanySetting
from core.money import fx, round_qty, round_money
from pricing import levels

from .models import Quotation, QuotationLine

DEFAULT_INTRO = "We are pleased to submit our quotation for your requirements as follows:"
DEFAULT_CLOSING = ("We trust the above meets your requirements. Our engineers' technical support and after-sales "
                   "service are at your disposal, and we look forward to receiving your order.")
DEFAULT_NOTES = ("This quotation excludes:\n"
                 "- Supply of materials not listed in this quotation\n"
                 "- Any work outside the quoted price list\n"
                 "Work is carried out on normal working days and hours (Monday – Friday, 09:00–17:00), excluding "
                 "Saturdays, Sundays and public holidays.")
DEFAULT_TERMS = {
    "price_term": "The above prices are net and exclude 9% GST",
    "delivery_term": "READY (subject to prior sale), INDENT (after receipt of PO)",
    "payment_term": "30% down payment, 70% within 45 days after completion of work",
    "payment_note": "Payment by TT, full amount (receiving side)",
    "extra_terms": "",
    "validity": "3 (three) days.",
}
# Isian yang "diingat" dari penawaran project terakhir user
REMEMBER = ["intro", "closing", "notes", "price_term", "delivery_term", "payment_term", "payment_note", "extra_terms",
            "validity", "city", "signer_title", "sf_percent", "round_to"]
ROUND_CHOICES = [(1, "S$ 1"), (10, "S$ 10"), (100, "S$ 100"), (500, "S$ 500"), (1000, "S$ 1,000"), (10000, "S$ 10,000"),
                 (100000, "S$ 100,000")]


def line_factor(line, header, step):
    """FP baris: level 0 = faktor manual; kosong = level default atas; n = Pn (Up/minus dari atas)."""
    lvl = levels.clean_level(line.get("price_level"))
    if lvl == 0:
        return Decimal(line.get("price_factor") or 0)
    return levels.level_factor(lvl or header.get("price_level") or 1, header.get("price_minus") or 0, step,
                               header.get("price_up") or 0)


def price_lines(header, lines):
    """Hitung @Price tiap baris yang punya harga dasar (di server, tidak percaya angka dari browser)."""
    step = CompanySetting.get().price_level_step
    rate = Decimal(header.get("eur_rate") or 0)
    doc_cur = getattr(header.get("customer"), "currency", None) or "SGD"    # pelanggan overseas → penawaran EUR
    out = []
    for l in lines:
        l = dict(l)
        base = l.get("list_price")
        if base not in (None, ""):
            cur = l.get("list_currency") or doc_cur
            if l.get("section") == QuotationLine.SERVICE:
                cur = doc_cur                    # biaya dasar jasa selalu dalam mata uang penawaran
            f = line_factor(l, header, step)
            l["unit_price"] = round_money(Decimal(base) * fx(cur, doc_cur, rate) * f)
            l["list_currency"] = cur
            if levels.clean_level(l.get("price_level")) != 0:
                l["price_factor"] = None
        l["price_up"] = l["price_minus"] = None   # Up/minus project selalu dari kotak atas
        l["ship_per_unit"] = 0
        out.append(l)
    return out


def suggest(cost, sf_percent, round_to):
    """Hitungan + SF%, dibulatkan ke atas kelipatan round_to."""
    v = Decimal(cost or 0) * (1 + Decimal(sf_percent or 0) / 100)
    step = Decimal(round_to or 1)
    return (v / step).to_integral_value(rounding=ROUND_CEILING) * step if v > 0 else Decimal(0)


def section_costs(lines):
    mat = svc = Decimal(0)
    for l in lines:
        total = round_money(round_qty(l["qty"]) * round_money(l["unit_price"]))
        if l.get("section") == QuotationLine.SERVICE:
            svc += total
        else:
            mat += total
    return mat, svc


PANEL_NAME_MAX = 60


def normalize_panels(panel_rows, lines):
    """Rapikan panel dari form → (panels, lines). panel_rows: [(indeks form, {"name", "material_price",
    "service_price"})] yang tidak dihapus; lines[i]["panel"] = indeks form panelnya.
    Baris dari panel yang dihapus ikut terbuang, panel tanpa baris dibuang, indeks dirapatkan dari 0, komponen set
    ikut panel baris setnya. Hasil satu panel tanpa nama = cara lama: panels [] dan harga panel itu dikembalikan
    lewat kunci "_single"."""
    known = [i for i, _ in panel_rows]
    if not known:
        raise BusinessError("Minimal satu panel harus diisi.")
    out, main_panel = [], None
    for l in lines:
        if l.get("per_set") not in (None, ""):
            idx = main_panel
        else:
            idx = l.get("panel")
            idx = main_panel = known[0] if idx is None else (idx if idx in known else None)
        if idx is not None:
            out.append(dict(l, panel=idx))
    used = [i for i in known if any(l["panel"] == i for l in out)]
    new_index = {i: n for n, i in enumerate(used)}
    rows = dict(panel_rows)
    panels = [{"name": " ".join((rows[i].get("name") or "").split()),
               "material_price": rows[i].get("material_price"), "service_price": rows[i].get("service_price")}
              for i in used]
    for l in out:
        l["panel"] = new_index[l["panel"]]
    if len(panels) == 1 and not panels[0]["name"]:
        return [], [dict(l, panel=None) for l in out], panels[0]
    seen = set()
    for n, p in enumerate(panels, 1):
        if not p["name"]:
            raise BusinessError(f"Panel {n}: isi nama panel (wajib bila penawaran berisi lebih dari satu panel).")
        if len(p["name"]) > PANEL_NAME_MAX:
            raise BusinessError(f"Panel {n}: nama panel maksimal {PANEL_NAME_MAX} huruf.")
        if p["name"].lower() in seen:
            raise BusinessError(f"Nama panel \"{p['name']}\" dipakai dua kali.")
        seen.add(p["name"].lower())
    return panels, out, None


def prepare(header, lines, panels=None):
    """→ (header, lines) siap disimpan: harga baris dihitung, harga dicetak kosong diisi usulan.
    panels (hasil normalize_panels) terisi = multi-panel: usulan & pembulatan dihitung per panel, lalu Material /
    Jasa di header = jumlah semua panel."""
    header = dict(header, kind=Quotation.PROJECT)
    lines = price_lines(header, lines)
    sf, rnd = header.get("sf_percent") or 0, header.get("round_to") or 1

    def printed(given, mat, svc):
        m, s = given.get("material_price"), given.get("service_price")
        return (round_money(suggest(mat, sf, rnd) if m in (None, "") else m),
                round_money(suggest(svc, sf, rnd) if s in (None, "") else s))

    if panels:
        saved = []
        for i, p in enumerate(panels):
            m, s = printed(p, *section_costs([l for l in lines if l.get("panel") == i]))
            saved.append({"name": p["name"], "material_price": str(m), "service_price": str(s)})
        header["panels"] = saved
        header["material_price"] = sum((Decimal(p["material_price"]) for p in saved), Decimal(0))
        header["service_price"] = sum((Decimal(p["service_price"]) for p in saved), Decimal(0))
    else:
        header["panels"] = []
        lines = [dict(l, panel=None) for l in lines]
        header["material_price"], header["service_price"] = printed(header, *section_costs(lines))
    return header, lines


def panel_view(q, lines=None):
    """Panel untuk surat / detail / Excel: [{name, mat_lines, svc_lines, material_cost, service_cost, material_price,
    service_price, total}]; [] bila penawaran satu kelompok. Baris berindeks panel rusak masuk panel pertama."""
    if not q.panels:
        return []
    lines = list(q.lines.all()) if lines is None else list(lines)
    out = []
    for i, p in enumerate(q.panels):
        mine = [l for l in lines if (l.panel if l.panel is not None and l.panel < len(q.panels) else 0) == i]
        mat = [l for l in mine if l.section != QuotationLine.SERVICE]
        svc = [l for l in mine if l.section == QuotationLine.SERVICE]
        mp, sp = Decimal(p.get("material_price") or 0), Decimal(p.get("service_price") or 0)
        out.append({"name": p.get("name", ""), "mat_lines": mat, "svc_lines": svc,
                    "material_cost": sum((l.line_total for l in mat), Decimal(0)),
                    "service_cost": sum((l.line_total for l in svc), Decimal(0)),
                    "material_price": mp, "service_price": sp, "total": mp + sp})
    return out


def finish(q):
    """Dipanggil setelah baris tersimpan: simpan hitungan per bagian; nilai penawaran = Material + Jasa dicetak."""
    mat = svc = Decimal(0)
    for l in q.lines.all():
        if l.section == QuotationLine.SERVICE:
            svc += l.line_total
        else:
            mat += l.line_total
    q.material_cost, q.service_cost = mat, svc
    q.subtotal = q.material_price + q.service_price
    q.save(update_fields=["material_cost", "service_cost", "subtotal", "updated_at"])


def defaults(user):
    co = CompanySetting.get()
    base = {"subject": "Penawaran", "intro": DEFAULT_INTRO, "closing": DEFAULT_CLOSING, "notes": DEFAULT_NOTES,
            "city": co.quotation_city, "sf_percent": Decimal("2.5"), "round_to": 100000, **DEFAULT_TERMS}
    last = (Quotation.objects.filter(created_by=user, kind=Quotation.PROJECT).order_by("-updated_at", "-id").first())
    if last:
        for f in REMEMBER:
            base[f] = getattr(last, f)
    return base


# ---------------------------------------------------------------- Excel kalkulasi (internal)
def calc_workbook(q):
    """Workbook kalkulasi internal, susunan sama dengan Excel project lama (harga dasar, FP, @Price, total, SF)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Kalkulasi"
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="A8DBE6")
    rp = "#,##0.00"
    ws.append([f"{q.number} — {q.customer_name}"])
    ws.append([q.project_title])
    ws.append([f"Kurs EUR: {q.eur_rate or 0:,.4f}" + f" · default {levels.label(q.price_level or 1, q.price_minus, q.price_up)}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    cols = ["No", "Description", "Type", "Qty", "UOM", "Brand", "Harga dasar", "Mata uang", "Level", "FP", "@Price", "Total",
            "Stock"]     # v1.10.98: + Level (sama seperti Excel penawaran komponen)
    step = CompanySetting.get().price_level_step
    hdr = {"price_level": q.price_level, "price_minus": q.price_minus, "price_up": q.price_up}

    def section(title, rows):
        ws.append([title])
        ws.cell(ws.max_row, 1).font = bold
        ws.append(cols)
        for c in ws[ws.max_row]:
            c.font, c.fill, c.border = bold, head_fill, box
        first = ws.max_row + 1
        for i, l in enumerate(rows, 1):
            fp, level = None, ""
            if l.list_price is not None:
                fp = float(line_factor({"price_level": l.price_level, "price_factor": l.price_factor}, hdr, step))
                lvl = levels.clean_level(l.price_level)
                level = "Manual" if lvl == 0 else levels.label(lvl or q.price_level or 1, q.price_minus, q.price_up)
            ws.append([i, l.description, l.type_code, float(l.qty), l.uom, l.brand,
                       float(l.list_price) if l.list_price is not None else None, l.list_currency or "",
                       level, fp, float(l.unit_price), float(l.line_total), l.stock_note])
            for c in ws[ws.max_row]:
                c.border = box
            for col in (7, 11, 12):
                ws.cell(ws.max_row, col).number_format = rp
            ws.cell(ws.max_row, 10).number_format = "0.0000"
        last = ws.max_row
        ws.append([""] * 10 + ["Jumlah", f"=SUM(L{first}:L{last})" if rows else 0])
        ws.cell(ws.max_row, 11).font = ws.cell(ws.max_row, 12).font = bold
        ws.cell(ws.max_row, 12).number_format = rp
        ws.append([])

    lines = list(q.lines.all())
    panels = panel_view(q, lines)
    for p in panels:        # multi-panel (v1.10.109): bagian Material & Jasa per panel
        section(f"{p['name']} — A. MATERIAL", p["mat_lines"])
        section(f"{p['name']} — B. JASA / ENGINEERING", p["svc_lines"])
    if not panels:
        section("A. MATERIAL", [l for l in lines if l.section != QuotationLine.SERVICE])
        section("B. JASA / ENGINEERING", [l for l in lines if l.section == QuotationLine.SERVICE])
    ws.append(["", "Rekap", "", "", "", "", "", "", "", "", "Hitungan", f"+ SF {q.sf_percent:g}%", "Dicetak"])
    for c in ws[ws.max_row]:
        c.font = bold
    sf = 1 + float(q.sf_percent) / 100
    rows = []
    for p in panels:
        rows += [(f"{p['name']} — Material", p["material_cost"], p["material_price"]),
                 (f"{p['name']} — Jasa", p["service_cost"], p["service_price"])]
    rows += [("Material", q.material_cost, q.material_price), ("Jasa", q.service_cost, q.service_price),
             ("Grand total", q.material_cost + q.service_cost, q.project_total)]
    for label, cost, price in rows:
        ws.append(["", label, "", "", "", "", "", "", "", "", float(cost), float(cost) * sf, float(price)])
        for col in (11, 12, 13):
            ws.cell(ws.max_row, col).number_format = rp
    for col, w in zip("ABCDEFGHIJKLM", (5, 44, 24, 7, 7, 12, 15, 9, 14, 9, 15, 16, 20)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=5):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")
    return wb
