"""Draft otomatis penawaran baru: isian form disimpan diam-diam (tiap ada perubahan & saat halaman ditinggal),
lalu bisa dilanjutkan dari daftar Penawaran. Tidak memakai nomor QTT."""
import re

from django import forms

from sales.models import Customer

from .models import QuotationAutosave

SKIP = {"csrfmiddlewaretoken", "autosave_id", "autosave_key", "kind", "token", "number", "number_auto"}
LINE = re.compile(r"^lines-(\d+)-(.+)$")
PANEL = re.compile(r"^panels-(\d+)-(.+)$")


def _data(post):
    out = {}
    for k in post:
        if k in SKIP or k.startswith(("lines-", "panels-")) and k.endswith(("TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS")):
            continue
        vals = post.getlist(k)
        out[k] = vals if len(vals) > 1 else vals[0]
    return out


def _lines(data):
    rows = {}
    for k, v in data.items():
        m = LINE.match(k)
        if m:
            rows.setdefault(int(m.group(1)), {})[m.group(2)] = v
    return [rows[i] for i in sorted(rows) if not rows[i].get("DELETE")]


def _filled(row):
    return any(str(row.get(f) or "").strip() for f in ("type_code", "description", "product"))


def save(user, kind, post, autosave_id=None):
    """Simpan/perbarui draft otomatis → QuotationAutosave, atau None bila isian masih kosong."""
    data = _data(post)
    n_lines = sum(1 for r in _lines(data) if _filled(r))
    name = (data.get("customer_name") or "").strip()
    if not name and str(data.get("customer") or "").isdigit():
        c = Customer.objects.filter(pk=int(data["customer"])).first()
        name = c.name if c else ""
    if not name and not n_lines:
        return None
    obj = QuotationAutosave.objects.filter(pk=autosave_id, user=user, kind=kind).first() if str(autosave_id or "").isdigit() else None
    key = re.sub(r"[^0-9A-Za-z-]", "", str(post.get("autosave_key") or ""))[:40]
    if obj is None and key:
        obj = QuotationAutosave.objects.filter(user=user, kind=kind, client_key=key).first()
    obj = obj or QuotationAutosave(user=user, kind=kind, client_key=key)
    obj.data, obj.customer_name, obj.attn, obj.n_lines = data, name[:200], (data.get("attn") or "")[:255], n_lines
    obj.save()
    return obj


def initial(obj, header_form_class):
    """(header_initial, lines_initial) untuk membuka kembali form dari draft otomatis."""
    data = obj.data
    h = {}
    for name, field in header_form_class.base_fields.items():
        if name in SKIP:
            continue
        if isinstance(field, forms.BooleanField):
            h[name] = str(data.get(name, "")).lower() in ("on", "1", "true")
        elif name in data:
            h[name] = data[name]
    lines = [{k: v for k, v in r.items() if k not in ("DELETE", "id")} for r in _lines(data)]
    return h, lines


def panels(user, autosave_id, lines):
    """Initial formset panel dari draft otomatis penawaran project; `lines` (hasil initial) diubah di tempat supaya
    `panel` tiap baris menunjuk indeks baru. Panel yang dihapus dibuang bersama barisnya."""
    obj = QuotationAutosave.objects.filter(pk=autosave_id, user=user).first()
    rows = {}
    for k, v in (obj.data if obj else {}).items():
        m = PANEL.match(k)
        if m:
            rows.setdefault(int(m.group(1)), {})[m.group(2)] = v
    keep = [i for i in sorted(rows) if not rows[i].get("DELETE")]
    if not keep:
        return []
    new_index = {str(i): n for n, i in enumerate(keep)}
    first = str(keep[0])
    lines[:] = [dict(r, panel=new_index[str(r.get("panel") or first)]) for r in lines
                if str(r.get("panel") or first) in new_index]
    return [{k: v for k, v in rows[i].items() if k != "DELETE"} for i in keep]


def finish(user, autosave_id):
    """Hapus draft otomatis setelah penawarannya benar-benar disimpan (atau dibuang)."""
    if str(autosave_id or "").isdigit():
        QuotationAutosave.objects.filter(pk=int(autosave_id), user=user).delete()
