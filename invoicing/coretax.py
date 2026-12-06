"""Export faktur pajak keluaran ke format impor Coretax DJP (XML TaxInvoiceBulk) — v1.9.95.

Satu invoice ber-PPN = satu <TaxInvoice>. Barang (stok) = Opt A, jasa/non-stok = Opt B.
PPN 11% dihitung dengan DPP nilai lain 11/12 × DPP dan tarif 12% (kode transaksi 04, aturan sejak 2025);
tarif lain memakai kode 01 dengan DPP apa adanya.
"""
import re
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import escape

from core.models import CompanySetting

ZERO = Decimal("0")
CENT = Decimal("0.01")
GOODS_CODE = "000000"            # kode barang/jasa umum
UNIT_CODE = "UM.0018"            # satuan default Coretax untuk semua baris; ubah di sini bila Finance memakai kode lain


def digits(s):
    return re.sub(r"\D", "", s or "")


def tin(npwp):
    """NPWP 15 digit (format lama) → 16 digit (diawali 0); 16 digit apa adanya; selain itu ''."""
    d = digits(npwp)
    if len(d) == 15:
        return "0" + d
    return d if len(d) == 16 else ""


def idtku(npwp, nitku=""):
    n = digits(nitku)
    if len(n) == 22:
        return n
    t = tin(npwp)
    return t + "000000" if t else ""


def q2(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def problems(inv):
    """Alasan invoice tidak bisa diekspor (list kosong = siap)."""
    s, c = inv.sale, inv.sale.customer
    out = []
    if not s.tax_enabled or not s.tax_rate:
        out.append("tanpa PPN")
    if s.status != "confirmed":
        out.append("penjualan batal")
    if not tin(c.npwp):
        out.append("NPWP pelanggan kosong / tidak 15–16 digit")
    return out


class TermInvoice:
    """Invoice termin Transaksi Project (sales.SaleTerm, v1.10.19) dalam bentuk yang dipakai export ini."""
    is_term = True

    def __init__(self, term):
        self.term, self.pk, self.sale = term, term.pk, term.sale
        self.number, self.invoice_date = term.number, term.invoice_date


def goods(inv):
    """Baris barang/jasa untuk satu invoice (DPP per baris, PPN dihitung dari DPP)."""
    s = inv.sale
    rate = Decimal(s.tax_rate)
    rows = []
    if getattr(inv, "is_term", False):                       # invoice termin (project / DP barang): 1 baris = DPP termin
        from sales.project_views import term_faktur_rows
        t = inv.term
        rows.append({"opt": "B" if t.basis == "service" else "A", "name": term_faktur_rows(t),
                     "price": t.dpp, "qty": Decimal("1"), "disc": ZERO, "base": q2(t.dpp)})
        lines, extra = [], ZERO
    else:
        from core.sets import merged

        from .services import invoice_lines
        lines = merged(invoice_lines(s, inv.delivery), "product_sku", "product_name")   # 1 baris per set (v1.10.56)
        base_total = sum((l.line_total for l in lines), ZERO)
        extra = Decimal(inv.taxable_amount) - base_total      # ongkir header (+) / potongan header (−)
        scale = (Decimal(inv.taxable_amount) / base_total) if extra < 0 and base_total else Decimal("1")
    for l in lines:
        rows.append({"opt": "A" if l.product.track_stock else "B", "name": l.product_name, "price": l.unit_price,
                     "qty": l.qty, "disc": l.discount_amount, "base": q2(l.line_total * scale)})
    if extra > 0:
        rows.append({"opt": "B", "name": "Ongkos kirim", "price": extra, "qty": Decimal("1"), "disc": ZERO, "base": extra})
    for r in rows:
        if rate == 11:
            r["other"] = q2(r["base"] * 11 / 12)
            r["rate"] = Decimal("12")
        else:
            r["other"] = r["base"]
            r["rate"] = rate
        r["vat"] = q2(r["other"] * r["rate"] / 100)
    return rows, ("04" if rate == 11 else "01")


def _t(tag, val):
    if val in (None, ""):
        return f"<{tag}/>"
    return f"<{tag}>{escape(str(val))}</{tag}>"


def _num(d):
    d = Decimal(d)
    return f"{d.quantize(CENT, rounding=ROUND_HALF_UP)}" if d != d.to_integral() else f"{int(d)}"


def build_xml(invoices):
    co = CompanySetting.get()
    seller = tin(co.npwp)
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<TaxInvoiceBulk xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="TaxInvoice.xsd">',
           f"  {_t('TIN', seller)}", "  <ListOfTaxInvoice>"]
    for inv in invoices:
        c = inv.sale.customer
        rows, code = goods(inv)
        out += ["    <TaxInvoice>",
                f"      {_t('TaxInvoiceDate', inv.invoice_date.isoformat())}",
                f"      {_t('TaxInvoiceOpt', 'Normal')}",
                f"      {_t('TrxCode', code)}",
                f"      {_t('AddInfo', '')}", f"      {_t('CustomDoc', '')}", f"      {_t('CustomDocMonthYear', '')}",
                f"      {_t('RefDesc', inv.number)}",
                f"      {_t('FacilityStamp', '')}",
                f"      {_t('SellerIDTKU', seller + '000000' if seller else '')}",
                f"      {_t('BuyerTin', tin(c.npwp))}",
                f"      {_t('BuyerDocument', 'TIN')}",
                f"      {_t('BuyerCountry', 'IDN')}",
                f"      {_t('BuyerDocumentNumber', '-')}",
                f"      {_t('BuyerName', (c.npwp_name or c.letter_name or c.name)[:100])}",
                f"      {_t('BuyerAdress', ' '.join((c.npwp_address or c.address or '').split()))}",
                f"      {_t('BuyerEmail', c.email)}",
                f"      {_t('BuyerIDTKU', idtku(c.npwp, c.nitku))}",
                "      <ListOfGoodService>"]
        for r in rows:
            out += ["        <GoodService>",
                    f"          {_t('Opt', r['opt'])}", f"          {_t('Code', GOODS_CODE)}",
                    f"          {_t('Name', ' '.join(r['name'].split())[:250])}", f"          {_t('Unit', UNIT_CODE)}",
                    f"          {_t('Price', _num(r['price']))}", f"          {_t('Qty', _num(r['qty']))}",
                    f"          {_t('TotalDiscount', _num(r['disc']))}", f"          {_t('TaxBase', _num(r['base']))}",
                    f"          {_t('OtherTaxBase', _num(r['other']))}", f"          {_t('VATRate', _num(r['rate']))}",
                    f"          {_t('VAT', _num(r['vat']))}", f"          {_t('STLGRate', '0')}", f"          {_t('STLG', '0')}",
                    "        </GoodService>"]
        out += ["      </ListOfGoodService>", "    </TaxInvoice>"]
    out += ["  </ListOfTaxInvoice>", "</TaxInvoiceBulk>", ""]
    return "\n".join(out).encode("utf-8")
