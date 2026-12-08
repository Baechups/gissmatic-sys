"""Pembaca price list: PDF PRICE FA (EUR), PDF PRICE LIST CP TERBARU (EUR, kolom P1 terbaru/sebelum NAIK),
PDF NET PRICE INOVANCE (Rupiah), Excel PL FA/DCP/CP (EUR).

Setiap parser mengembalikan list dict: sku, brand, currency, price, moq, group, coo, ex_work, description, note, source.
"""
import re
import shutil
import subprocess
import tempfile
from decimal import Decimal, InvalidOperation


class PriceListError(Exception):
    pass


def norm_sku(s):
    """Kunci pencocokan: huruf besar, tanpa spasi/tanda hubung (titik tetap: MD290T1.1G ≠ MD290T11G)."""
    return re.sub(r"[\s\-]", "", str(s or "")).upper()


def _dec(v):
    if v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip()
    if not s or s in ("-", "—"):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _idr(s):
    """'2.588.250' → 2588250"""
    return Decimal(re.sub(r"[^\d]", "", s))


def _eur_pdf(s):
    """Angka EUR di PDF memakai titik ribuan ('1.341' = 1341) dan koma desimal."""
    s = s.strip()
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(".", "")
    return Decimal(s)


def pdf_text(path):
    if not shutil.which("pdftotext"):
        raise PriceListError("pdftotext (poppler-utils) belum terpasang di server.")
    out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, timeout=60)
    if out.returncode != 0:
        raise PriceListError("PDF tidak bisa dibaca.")
    return out.stdout.decode("utf-8", "replace")


SIEMENS_ROW = re.compile(
    r"^\s*(\d+)\s+([0-9A-Z][0-9A-Z\-\.]{5,})\s+(\d+)\s+(\S{1,3})\s+([A-Za-z][A-Za-z \.]*?)\s+(\S+)\s+([\d\.,]+)\s*$")
INOVANCE_ROW = re.compile(
    r"^\s*(\d+)\s+(.*?)\s+([A-Za-z][\w\-\./]*\d[\w\-\./]*)\s+([\d]+(?:[,\.]\d+)?)\s+([\d\.]{4,})\s*(.*)$")
# Format "PRICE LIST CP TERBARU": NO | Material ID | MOQ | PRC GROUP | P1 OLD | P1 ... | P1 .. (EUR) | NAIK
CP_ROW = re.compile(r"^\s*\d+\s+([0-9A-Za-z][0-9A-Za-z\-\.:]{3,})\s+(\d+)\s+(\S{1,3})\s+(.+?)\s*$")


def _eur_cell(s):
    """Satu sel harga EUR di PDF; '-'/kosong/non-angka → None."""
    s = (s or "").strip()
    if not s or s in ("-", "—") or not re.match(r"^[\d\.,]+$", s):
        return None
    try:
        v = _eur_pdf(s)
    except (InvalidOperation, ValueError):
        return None
    return v if v > 0 else None


def parse_cp_pdf_text(text, source):
    """Harga = kolom EUR (P1 terbaru), yaitu angka terakhir sebelum kolom NAIK."""
    rows = []
    for line in text.splitlines():
        if not re.match(r"^\s*\d+\s+[0-9A-Za-z]", line):
            continue
        m = CP_ROW.match(line)
        if not m:
            continue
        sku, moq, group, rest = m.groups()
        toks = rest.split()
        if len(toks) >= 2:
            toks = toks[:-1]  # buang kolom NAIK (faktor/#DIV/0!)
        price = None
        for t in reversed(toks):
            price = _eur_cell(t)
            if price is not None:
                break
        if price is None:
            continue
        rows.append({"sku": sku, "brand": "SIEMENS", "currency": "EUR", "price": price,
                     "moq": moq, "group": group, "coo": "", "ex_work": "",
                     "description": "", "note": "", "source": source})
    return rows


def parse_siemens_pdf_text(text, source):
    rows = []
    for line in text.splitlines():
        m = SIEMENS_ROW.match(line)
        if not m:
            continue
        rows.append({"sku": m.group(2), "brand": "SIEMENS", "currency": "EUR", "price": _eur_pdf(m.group(7)),
                     "moq": m.group(3), "group": m.group(4), "coo": m.group(5).strip(), "ex_work": m.group(6),
                     "description": "", "note": "", "source": source})
    return rows


def parse_inovance_pdf_text(text, source):
    rows = []
    for line in text.splitlines():
        m = INOVANCE_ROW.match(line)
        if not m:
            continue
        desc = " ".join(m.group(2).split())
        rows.append({"sku": m.group(3), "brand": "INOVANCE", "currency": "SGD", "price": _idr(m.group(5)),
                     "moq": "", "group": "", "coo": "", "ex_work": "", "description": desc,
                     "note": " ".join(m.group(6).split()), "source": source})
    return rows


def parse_pdf(path, source):
    text = pdf_text(path)
    up = text.upper()
    if "INOVANCE" in source.upper() or "NET ( RUPIAH )" in up or "RUPIAH" in up:
        rows = parse_inovance_pdf_text(text, source)
    elif "NAIK" in up and "MATERIAL ID" in up:
        rows = parse_cp_pdf_text(text, source)
    else:
        rows = parse_siemens_pdf_text(text, source)
    if not rows:
        raise PriceListError("Tidak ada baris harga yang dikenali di PDF ini.")
    return rows


def parse_xlsx(path, source):
    """Format PL FA CP: beberapa bagian, masing-masing diawali judul 'PRICE LIST ...' lalu header NO/Material ID/.../P1."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        raise PriceListError(f"Excel tidak bisa dibaca: {e}")
    rows = []
    try:
        for ws in wb.worksheets:
            cols, section = None, source
            for r in ws.iter_rows(values_only=True):
                cells = [("" if v is None else v) for v in r]
                texts = [str(v).strip().upper() for v in cells]
                joined = " ".join(t for t in texts if t)
                if "PRICE LIST" in joined and not any(t == "MATERIAL ID" for t in texts):
                    section = " ".join(str(v).strip() for v in cells if str(v).strip())
                    continue
                if "MATERIAL ID" in texts:
                    cols = {"sku": texts.index("MATERIAL ID")}
                    for i, t in enumerate(texts):
                        if t.startswith("P1"):
                            cols["price"] = i
                            cols["currency"] = "SGD" if ("RP" in t and "EUR" not in t and "KURS" not in t) else "EUR"
                        elif t == "MOQ":
                            cols["moq"] = i
                        elif t in ("GRUP", "GROUP"):
                            cols["group"] = i
                        elif t in ("EX-WORK", "EX-WORKS", "EX WORK"):
                            cols["ex_work"] = i
                        elif t == "COO":
                            cols["coo"] = i
                        elif t.startswith("INFORMASI") or t in ("KETERANGAN", "NOTE"):
                            cols["note"] = i
                    continue
                if not cols or "price" not in cols:
                    continue
                sku = str(cells[cols["sku"]]).strip() if cols["sku"] < len(cells) else ""
                price = _dec(cells[cols["price"]]) if cols["price"] < len(cells) else None
                if not sku or price is None or price <= 0:
                    continue
                g = lambda k: str(cells[cols[k]]).strip() if k in cols and cols[k] < len(cells) else ""  # noqa: E731
                rows.append({"sku": sku, "brand": "SIEMENS", "currency": cols["currency"], "price": price,
                             "moq": g("moq"), "group": g("group"), "coo": g("coo"), "ex_work": g("ex_work"),
                             "description": "", "note": g("note"), "source": section})
    finally:
        wb.close()   # mode read_only menahan file terbuka
    if not rows:
        raise PriceListError("Tidak ada baris harga yang dikenali di Excel ini (butuh kolom 'Material ID' dan 'P1').")
    return rows


CSV_FIELDS = ["sku", "brand", "currency", "price", "moq", "group", "coo", "ex_work", "description", "note", "source"]


def parse_csv(path, source):
    import csv
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            price = _dec(r.get("price"))
            if not r.get("sku") or price is None or price <= 0:
                continue
            row = {k: (r.get(k) or "").strip() for k in CSV_FIELDS}
            row["price"] = price
            row["currency"] = (row["currency"] or "EUR").upper()
            if row["currency"] not in ("EUR", "SGD"):
                raise PriceListError(f"Mata uang tidak dikenal untuk {row['sku']}: {row['currency']}")
            row["source"] = row["source"] or source
            rows.append(row)
    if not rows:
        raise PriceListError("CSV kosong atau kolom tidak sesuai (sku, currency, price, ...).")
    return rows


def parse_file(upload_or_path, filename):
    """Deteksi dari ekstensi. upload_or_path: path atau file Django."""
    name = filename.rsplit("/", 1)[-1]
    source = re.sub(r"\.(pdf|xlsx|xlsm)$", "", name, flags=re.I).replace("_", " ").strip()
    path = upload_or_path
    tmp = None
    if hasattr(upload_or_path, "read"):
        tmp = tempfile.NamedTemporaryFile(suffix="." + name.rsplit(".", 1)[-1].lower(), delete=False)
        for chunk in (upload_or_path.chunks() if hasattr(upload_or_path, "chunks") else [upload_or_path.read()]):
            tmp.write(chunk)
        tmp.close()
        path = tmp.name
    try:
        low = name.lower()
        if low.endswith(".pdf"):
            return parse_pdf(path, source)
        if low.endswith(".csv"):
            return parse_csv(path, source)
        if low.endswith((".xlsx", ".xlsm")):
            return parse_xlsx(path, source)
        raise PriceListError("Gunakan file PDF, Excel (.xlsx) atau CSV.")
    finally:
        if tmp:
            import os
            os.unlink(tmp.name)
