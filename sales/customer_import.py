"""Impor / perbarui data pelanggan dari Excel (mis. hasil rekap kepala surat penawaran lama).

Kolom yang dibaca (judul di baris 1, urutan bebas, kolom lain diabaikan):
  Pelanggan · Nama di surat · Attn · Kota pelanggan · Telp · Email · Termin (hari)
Sheet opsional "Kontak": Pelanggan · Attn · Bagian · HP / Telp · Email — semua orang per PT (tidak dobel).
Tanpa sheet Kontak, kolom Attn dipecah per orang ("Ibu Ida, Ibu Nita" → 2 kontak).
Pelanggan dicocokkan dengan nama yang dinormalisasi (tanpa PT/CV/Tbk, tanda baca, huruf besar/kecil).
Default hanya mengisi kolom yang masih kosong; centang "timpa" untuk mengganti data yang sudah ada.
"""
import re

from django.core.validators import validate_email
from django.db import transaction

from core import audit
from core.exceptions import BusinessError

from .contacts import add_contacts, split_attn
from .contacts import name_key as person_key
from .models import Customer
from .services import sync_doc_name

COLUMNS = {
    "name": ("pelanggan", "nama pelanggan", "customer"),
    "letter_name": ("nama di surat",),
    "contact_person": ("attn", "kontak", "nama kontak"),
    "city": ("kota pelanggan", "kota"),
    "phone": ("telp", "telepon", "phone", "nomor telepon"),
    "email": ("email",),
    "payment_terms_days": ("termin (hari)", "termin", "termin pembayaran (hari)"),
}
FIELDS = ["letter_name", "city", "phone", "email", "payment_terms_days"]
LABELS = {"letter_name": "Nama di surat", "city": "Kota", "phone": "Telp", "email": "Email",
          "payment_terms_days": "Termin (hari)"}
CONTACT_COLUMNS = {"customer": ("pelanggan", "nama pelanggan", "customer"), "name": ("attn", "nama", "kontak"),
                   "position": ("bagian", "jabatan", "bagian / jabatan"), "phone": ("hp / telp", "hp", "telp", "telepon"),
                   "email": ("email",)}
MAX_ROWS = 2000


def name_key(name):
    n = (name or "").upper().replace("&", " DAN ")
    n = re.sub(r"\b(PT|CV|UD|TBK|PERSERO|THE)\b\.?", " ", n)
    return re.sub(r"[^A-Z0-9]", "", n)


def _text(v, size):
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()[:size]


def read_rows(fileobj):
    """→ list of dict per baris Excel (sudah dibersihkan). BusinessError bila format salah / file rusak."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(fileobj, read_only=True, data_only=True)
        rows = _read_customers(wb.worksheets[0])
        contacts = _read_contacts(wb["Kontak"]) if "Kontak" in wb.sheetnames else None
        wb.close()
    except BusinessError:
        raise
    except Exception:   # zip/xml rusak bisa baru ketahuan saat baris dibaca
        raise BusinessError("File tidak bisa dibaca. Pastikan formatnya Excel .xlsx dan tidak rusak.")
    for r in rows:
        people = contacts.get(name_key(r["name"])) if contacts is not None else None
        if not people:
            people = [{"name": n, "position": "", "phone": "", "email": ""} for n in split_attn(r["contact_person"])]
            if people and r["email"]:
                people[0]["email"] = r["email"]
        r["contacts"] = people
    return rows


def _header_index(head, columns):
    head = [str(h or "").strip().lower() for h in head]
    idx = {}
    for field, names in columns.items():
        for i, h in enumerate(head):
            if h in names and field not in idx:
                idx[field] = i
    return idx


def _read_contacts(ws):
    """Sheet Kontak → {kunci nama PT: [kontak...]} (urutan baris dipertahankan; baris pertama per PT = utama)."""
    it = ws.iter_rows(values_only=True)
    idx = _header_index(next(it, []), CONTACT_COLUMNS)
    out = {}
    if "customer" not in idx or "name" not in idx:
        return out
    for r in it:
        get = lambda f: r[idx[f]] if f in idx and idx[f] < len(r) else None  # noqa: E731
        k, name = name_key(_text(get("customer"), 200)), _text(get("name"), 100)
        if k and name:
            out.setdefault(k, []).append({"name": name, "position": _text(get("position"), 100),
                                          "phone": _text(get("phone"), 50),
                                          "email": _valid_email(_text(get("email"), 254))})
    return out


def _valid_email(email):
    if not email:
        return ""
    try:
        validate_email(email)
        return email
    except Exception:
        return ""


def _read_customers(ws):
    it = ws.iter_rows(values_only=True)
    idx = _header_index(next(it, []), COLUMNS)
    if "name" not in idx:
        raise BusinessError("Kolom 'Pelanggan' tidak ditemukan di baris pertama.")
    rows = []
    for n, r in enumerate(it, start=2):
        if len(rows) >= MAX_ROWS:
            raise BusinessError(f"Maksimal {MAX_ROWS} baris per impor.")
        get = lambda f: r[idx[f]] if f in idx and idx[f] < len(r) else None  # noqa: E731
        name = _text(get("name"), 200)
        if not name:
            continue
        email = _valid_email(_text(get("email"), 254))
        days = get("payment_terms_days")
        try:
            days = int(float(days)) if days not in (None, "") else None
        except (TypeError, ValueError):
            days = None
        if days is not None and not 0 <= days <= 365:
            days = None
        rows.append({"row": n, "name": name, "letter_name": _text(get("letter_name"), 200),
                     "contact_person": _text(get("contact_person"), 100), "city": _text(get("city"), 100),
                     "phone": _text(get("phone"), 50), "email": email, "payment_terms_days": days})
    if not rows:
        raise BusinessError("Tidak ada baris pelanggan di file.")
    return rows


def plan(rows, overwrite=False):
    """Rencana per baris: {action: baru/ubah/sama, customer_id, changes: {field: (lama, baru)}}."""
    existing = {}
    for c in Customer.objects.prefetch_related("contacts").order_by("-is_active", "pk"):
        existing.setdefault(name_key(c.name), c)
        if c.letter_name:
            existing.setdefault(name_key(c.letter_name), c)
    out, seen = [], set()
    for r in rows:
        k = name_key(r["name"])
        if not k or k in seen:
            continue   # baris ganda di file → yang pertama dipakai
        seen.add(k)
        c = existing.get(k)
        changes = {}
        for f in FIELDS:
            new = r.get(f)
            if new in (None, ""):
                continue
            old = getattr(c, f) if c else None
            if old in (None, "") or (overwrite and old != new):
                if old != new:
                    changes[f] = (old, new)
        have = {person_key(x.name) for x in c.contacts.all()} if c else set()
        new_contacts = []
        for x in r.get("contacts") or []:
            pk = person_key(x["name"])
            if pk and pk not in have:
                have.add(pk)
                new_contacts.append(x["name"])
        action = "baru" if c is None else ("ubah" if changes or new_contacts else "sama")
        out.append({**r, "action": action, "customer_id": c.pk if c else None,
                    "current_name": c.name if c else "", "changes": changes, "new_contacts": new_contacts})
    return out


@transaction.atomic
def apply(rows, user, overwrite=False):
    """Simpan rencana impor. → (baru, diubah, kontak baru)."""
    created = updated = n_contacts = 0
    for p in plan(rows, overwrite):
        if p["action"] == "sama":
            continue
        if p["action"] == "baru":
            c = Customer.objects.create(
                name=p["name"], letter_name=p["letter_name"], city=p["city"],
                phone=p["phone"], email=p["email"], address=p["city"],
                payment_terms_days=p["payment_terms_days"])
            n_contacts += add_contacts(c, p.get("contacts") or [])
            audit.log(user, "pelanggan.impor_buat", c, data={**{f: str(getattr(c, f)) for f in FIELDS},
                                                             "kontak": p["new_contacts"]})
            created += 1
        else:
            c = Customer.objects.select_for_update().get(pk=p["customer_id"])
            for f, (_, new) in p["changes"].items():
                setattr(c, f, new)
            if not c.address and c.city:
                c.address = c.city
            c.save()
            sync_doc_name(c)
            n_contacts += add_contacts(c, p.get("contacts") or [])
            audit.log(user, "pelanggan.impor_ubah", c,
                      data={**{f: {"sebelum": str(o), "sesudah": str(n)} for f, (o, n) in p["changes"].items()},
                            "kontak_baru": p["new_contacts"]})
            updated += 1
    return created, updated, n_contacts
