"""Barang 1 set (v1.10.56): satu baris dijual sebagai set (harga & total di baris set) + komponen dari katalog.

Komponen disimpan sebagai baris biasa (QuotationLine / SaleLine) dengan `parent` = baris set dan `per_set` = qty per
1 set; qty komponen = qty set × per_set, harga 0. Karena baris biasa, stok, Ready/Indent, booking, SJ & PO Indent
berjalan per komponen tanpa kode khusus. Cetakan untuk pelanggan (penawaran, invoice, faktur, Coretax) menggabung
komponen ke baris setnya lewat `merged`.

Kontrak data baris yang dikirim ke service: dict dengan `per_set` terisi = komponen dari baris set (dict tanpa
`per_set`) terdekat di atasnya.
"""
from decimal import Decimal

from core.exceptions import BusinessError
from core.money import round_qty


def group(rows):
    """Baris formset → urutan simpan. rows: [(indeks form, cleaned_data)]; cleaned_data["set_of"] = indeks form baris
    setnya (komponen; qty yang diketik = qty per set). Komponen ditaruh tepat di bawah baris setnya, harga dikosongkan;
    komponen yang baris setnya dihapus ikut terbuang."""
    parts = {}
    for _, d in rows:
        if d.get("set_of") is not None:
            parts.setdefault(d["set_of"], []).append(d)
    out = []
    for i, d in rows:
        if d.get("set_of") is not None:
            continue
        out.append(dict(d, per_set=None))
        for c in parts.get(i, []):
            out.append(dict(c, per_set=c["qty"], unit_price=Decimal(0), list_price=None, ship_per_unit=0,
                            discount_nominal=None))      # komponen tanpa harga → tanpa diskon rupiah (v1.10.99)
    return out


def expand(lines, label="Baris"):
    """Isi qty komponen = qty set × per_set (dict diubah di tempat). Komponen harus di bawah baris set."""
    main = None
    for i, l in enumerate(lines, start=1):
        if l.get("per_set") in (None, ""):
            main = l
            continue
        if main is None:
            raise BusinessError(f"{label} {i}: komponen harus di bawah baris set.")
        per = round_qty(l["per_set"])
        if per <= 0:
            raise BusinessError(f"{label} {i}: qty per set harus lebih dari 0.")
        l["per_set"] = per
        l["qty"] = round_qty(round_qty(main["qty"]) * per)
        l["unit_price"] = Decimal(0)
    return lines


def initial(lines, rows):
    """Initial formset dari baris tersimpan: komponen diberi set_of (indeks baris set) & qty = per set."""
    index = {l.pk: i for i, l in enumerate(lines)}
    for l, r in zip(lines, rows):
        if l.parent_id in index:
            r["set_of"] = index[l.parent_id]
            r["qty"] = l.per_set
    return rows


def copy(lines, make):
    """Salin baris tersimpan ke dict service (revisi, salin, konversi). make(baris) → dict atau None (dilewati);
    komponen diberi per_set, komponen dari baris set yang dilewati ikut dilewati."""
    out, keep = [], set()
    for l in lines:
        if l.parent_id and l.parent_id not in keep:
            continue
        d = make(l)
        if d is None:
            continue
        if l.parent_id:
            d["per_set"] = l.per_set
        else:
            keep.add(l.pk)
        out.append(d)
    return out


PRINT_SEP = " +\n"      # satu kode per baris di dokumen PDF (template memakai linebreaksbr)


def merged(lines, code="type_code", desc="description", sep=" + "):
    """Baris untuk cetakan pelanggan: komponen digabung ke baris setnya → hanya baris utama; kode jadi
    "A + B + C" (sep " +\\n" = satu kode per baris di PDF, tampilkan dengan linebreaksbr) dan deskripsi komponen
    ditambahkan per baris berawalan "+ ". Hanya mengubah objek di memori (jangan disimpan). Baris utama mendapat .set_parts (daftar komponen)."""
    lines = list(lines)
    out, by_pk = [], {}
    for l in lines:
        if l.parent_id is None:
            l.set_parts = []
            out.append(l)
            by_pk[l.pk] = l
    for l in lines:
        p = by_pk.get(l.parent_id)
        if p is not None:
            p.set_parts.append(l)
    for p in out:
        if p.set_parts:
            setattr(p, code, sep.join([getattr(p, code)] + [getattr(c, code) for c in p.set_parts]))
            texts = [(getattr(p, desc) or "").strip()]
            texts += ["+ " + (getattr(c, desc) or "").strip().lstrip("+").strip() for c in p.set_parts]
            setattr(p, desc, "\n".join(t for t in texts if t))
    return out
