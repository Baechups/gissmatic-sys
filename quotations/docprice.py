"""Harga untuk DOKUMEN penawaran (PDF/cetak): ongkos kirim tidak ditampilkan ke pelanggan,
melainkan dibagi ke harga barang secara proporsional terhadap nilai tiap baris.

Data internal (Quotation.shipping_cost, harga baris) tidak diubah — ini hanya untuk tampilan dokumen.
Total di dokumen = subtotal + ongkos kirim (tepat ke rupiah), kecuali kasus langka di mana tidak ada
baris ber-qty 1 dan sisa pembagian tidak habis dibagi qty; selisihnya maksimal (qty − 1) rupiah.
"""
from decimal import ROUND_FLOOR, Decimal
from types import SimpleNamespace

ONE = Decimal("1")


def _floor(x):
    return x.to_integral_value(rounding=ROUND_FLOOR)


def document_lines(q):
    """→ (lines, total) untuk dokumen. lines: objek dengan field yang dipakai template."""
    from core.sets import PRINT_SEP, merged
    src = merged(q.lines.all(), sep=PRINT_SEP)          # barang 1 set: komponen digabung ke baris set (v1.10.56)
    out = [SimpleNamespace(type_code=l.type_code, description=l.description, qty=l.qty, uom=l.uom,
                           stock_note=l.stock_note, unit_price=l.unit_price, line_total=l.line_total)
           for l in src]
    ship = _floor(Decimal(q.shipping_cost or 0))
    if ship <= 0 or not out:
        return out, sum((l.line_total for l in out), Decimal(0))

    # 1) Bagi ongkir per baris (largest remainder, kelipatan Rp 1)
    weights = [max(l.line_total, Decimal(0)) for l in out]
    tot_w = sum(weights)
    if tot_w <= 0:
        weights, tot_w = [Decimal(1)] * len(out), Decimal(len(out))
    raw = [ship * w / tot_w for w in weights]
    share = [_floor(r) for r in raw]
    rest = int(ship - sum(share))
    for i in sorted(range(len(out)), key=lambda i: raw[i] - share[i], reverse=True)[:rest]:
        share[i] += ONE

    # 2) Ubah jadi tambahan harga satuan (bilangan bulat); kumpulkan sisa yang tidak habis dibagi qty
    add = []
    leftover = Decimal(0)
    for l, s in zip(out, share):
        a = _floor(s / l.qty) if l.qty > 0 else Decimal(0)
        add.append(a)
        leftover += s - a * l.qty

    # 3) Sisa → baris ber-qty 1 (nilai terbesar), bila tidak ada → baris ber-qty terkecil (dibulatkan ke atas)
    if leftover > 0:
        ones = [i for i, l in enumerate(out) if l.qty == 1]
        if ones:
            i = max(ones, key=lambda i: out[i].line_total)
            add[i] += leftover
        else:
            i = min(range(len(out)), key=lambda i: (out[i].qty, -out[i].line_total))
            add[i] += -_floor(-leftover / out[i].qty)  # ceil

    for l, a in zip(out, add):
        l.unit_price = l.unit_price + a
        l.line_total = l.line_total + a * l.qty
    return out, sum((l.line_total for l in out), Decimal(0))
