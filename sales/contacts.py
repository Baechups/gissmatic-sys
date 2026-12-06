"""Kontak (Attn) pelanggan: memecah teks Attn, menambah kontak baru tanpa dobel, menjaga satu kontak utama."""
import json
import re

from django.core.validators import validate_email

from .models import CustomerContact

TITLE = r"(?:bpk|bp|bapak|pak|ibu|bu|mr|mrs|ms|miss|sdr|saudara|mbak|mas)\b"


def split_attn(text):
    """'Ibu Ida, Ibu Nita' / 'Bpk. A; Bpk. B' / 'Bpk. A / Bpk B' → ['Ibu Ida', 'Ibu Nita']."""
    parts = []
    for chunk in re.split(r"[,;\n]", text or ""):
        parts += re.split(r"\s*/\s*(?=" + TITLE + ")", chunk, flags=re.I)   # 'Bpk. A / Bpk B'; 'Bpk/ Ibu X' tetap satu
    out = []
    for p in parts:
        p = " ".join((p or "").split()).strip(" .,;/-")
        if re.fullmatch(TITLE, p, flags=re.I):
            continue   # sisa 'Bpk' dari 'Bpk/ Ibu X'
        if len(p) >= 2 and p.lower() not in [o.lower() for o in out]:
            out.append(p[:100])
    return out


def name_key(name):
    """Kunci pembanding nama orang: tanpa sapaan & tanda baca. 'Bpk. Agus' = 'bpk agus' = 'Agus'."""
    n = re.sub(r"^" + TITLE + r"\.?\s*", "", (name or "").strip(), flags=re.I)
    return re.sub(r"[^a-z0-9]", "", n.lower())


def _clean_email(e):
    e = (e or "").strip()[:254]
    if not e:
        return ""
    try:
        validate_email(e)
        return e
    except Exception:
        return ""


def ensure_primary(customer):
    """Tepat satu kontak utama (bila ada kontak); nama kontak utama disalin ke Customer.contact_person."""
    contacts = list(customer.contacts.order_by("-is_primary", "id"))
    if not contacts:
        return
    first = contacts[0]
    customer.contacts.exclude(pk=first.pk).filter(is_primary=True).update(is_primary=False)
    if not first.is_primary:
        first.is_primary = True
        first.save(update_fields=["is_primary"])
    if customer.contact_person != first.name:
        customer.contact_person = first.name
        customer.save(update_fields=["contact_person", "updated_at"])


def add_contacts(customer, people, primary_if_none=True):
    """people: [{name, position?, phone?, email?}] → kontak baru yang belum ada (dicocokkan per nama).
    Kontak yang sudah ada hanya dilengkapi kolom kosongnya. → jumlah kontak baru."""
    existing = {name_key(c.name): c for c in customer.contacts.all()}
    created = 0
    for p in people:
        name = " ".join((p.get("name") or "").split())[:100]
        k = name_key(name)
        if not k:
            continue
        data = {"position": (p.get("position") or "").strip()[:100], "phone": (p.get("phone") or "").strip()[:50],
                "email": _clean_email(p.get("email"))}
        c = existing.get(k)
        if c is None:
            c = CustomerContact.objects.create(customer=customer, name=name, **data)
            existing[k] = c
            created += 1
        else:
            changed = [f for f, v in data.items() if v and not getattr(c, f)]
            for f in changed:
                setattr(c, f, data[f])
            if changed:
                c.save(update_fields=changed)
    if primary_if_none:
        ensure_primary(customer)
    return created


def sync_from_quotation(customer, attn_text, new_contacts_json=""):
    """Setelah penawaran disimpan: orang di Attn yang belum jadi kontak → ditambahkan,
    dan "+ orang baru" (JSON dari form) disimpan lengkap dengan HP/email/bagian."""
    extra, skip = [], set()
    try:
        for p in json.loads(new_contacts_json or "[]"):
            if not isinstance(p, dict):
                continue
            if p.get("save", True):
                extra.append(p)
            else:
                skip.add(name_key(p.get("name")))   # "Simpan ke data kontak" tidak dicentang
    except (ValueError, TypeError):
        pass
    people = extra + [{"name": n} for n in split_attn(attn_text) if name_key(n) not in skip]
    return add_contacts(customer, people)
