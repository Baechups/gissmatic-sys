"""Tampilan bahasa Inggris — satu bahasa untuk semua user (settings.UI_LANGUAGE = "en"), tanpa pilihan Indonesia.

Cara kerja:
- Teks sumber tetap bahasa Indonesia. Terjemahan ada di `locale/en/LC_MESSAGES/django.po` (dikompilasi ke `.mo`
  dengan `python scripts/po2mo.py`; tidak butuh gettext terpasang).
- Template TIDAK perlu diberi `{% trans %}`: saat bahasa aktif bukan Indonesia, pemuat template di bawah menerjemahkan
  potongan teks statis (teks di antara tag HTML + atribut title/placeholder/aria-label/alt/data-label/data-confirm) lewat katalog.
  Potongan yang belum ada di katalog tampil apa adanya (Indonesia). Isi `{{ variabel }}` (data yang diketik user)
  tidak disentuh. Bila urutan kata perlu berubah, pakai `{% blocktrans %}` biasa di template itu.
- Semua template diterjemahkan KECUALI yang ada di `DOCUMENTS`: dokumen untuk pelanggan/supplier (penawaran, invoice,
  surat jalan, PO, berita acara, statement, PDF) selalu bahasa Indonesia.
- Teks yang datang dari kode Python (pesan, label form, pilihan/status, pesan galat, notifikasi) TIDAK diubah di
  sumbernya dan tetap disimpan dalam bahasa Indonesia. Terjemahannya dilakukan saat tampil: pemuat template menambahkan
  filter `|tr` ke setiap `{{ variabel }}` yang berada di teks halaman (bukan di dalam atribut/tag, <script>, <style>,
  <textarea>). `tr` hanya mengganti teks yang PERSIS ada di katalog. Pola berisi `{}` (mis. msgid
  "Penjualan {} dikonfirmasi." → msgstr "Sale {0} confirmed.") HANYA dicoba untuk variabel pesan sistem (`PATTERN_VARS`:
  pesan kilat, galat form, notifikasi), supaya data ketikan user (nama pelanggan, catatan) tidak ikut tertulis ulang.
  Nilai isian form (value="…", isi textarea) dan pilihan dari data master (ModelChoiceField) tidak pernah
  diterjemahkan, jadi data yang disimpan tidak berubah.
- Teks di JavaScript memakai `t("…")` / `tf("… {0} …", a)` (static/js/app.js) dengan kamus dari `js_catalog()`.
"""
import gettext as _gettext
import html as _html
import json
import re
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.template.loaders import app_directories, cached, filesystem
from django.utils import translation
from django.utils.functional import Promise
from django.utils.safestring import SafeData, mark_safe

DEFAULT = "id"          # bahasa teks sumber (tanpa terjemahan)

# Dokumen untuk pelanggan/supplier & ekspor PDF: SELALU bahasa Indonesia, tidak pernah diterjemahkan.
# (core/tests_i18n.py memastikan daftar ini lengkap dan isi dokumen sama persis di kedua bahasa.)
DOCUMENTS = frozenset((
    "documents/_doc_css.html", "documents/_m_top.html", "documents/_m_company.html",
    "quotations/document.html", "quotations/project_document.html", "quotations/export_pdf.html",
    "quotations/_body.html", "quotations/_project_body.html", "quotations/_project_panels.html",
    "invoicing/invoice_document.html", "invoicing/_invoice_body.html",
    "delivery/document.html", "delivery/_body.html",
    "finance/po_document.html", "finance/_po_body.html", "finance/_po_css.html",
    "sales/export_pdf.html", "sales/statement.html", "sales/berita_acara.html", "sales/ptx_berita_acara.html",
    "sales/ptx_invoice_document.html", "sales/_ptx_invoice_body.html",
    "returns/pdf.html", "rma/pdf.html",
))
# Sudah ditulis dalam bahasa Inggris (bukan lewat katalog)
SEPARATE = frozenset(("core/guide_content_en.html",))

_TAG = re.compile(r"({%.*?%}|{{.*?}}|{#.*?#})", re.S)
_ATTR = re.compile(r'\b(title|placeholder|aria-label|alt|data-label|data-confirm|data-noun|data-search)="([^"<>]*)"')
_RAW = re.compile(r"<(script|style|textarea)\b", re.I)
_NO_TR = re.compile(r"block\.super|\|\s*(escapejs|urlencode|json_script|slugify|iriencode|addslashes)\b")
_LETTER = re.compile(r"[A-Za-zÀ-ÿ]")


# Konteks katalog per template: teks yang sama diterjemahkan berbeda di menu (jamak: "Customers") dan di halaman
# (tunggal: "Customer"). Di .po: `msgctxt "menu"`.
CONTEXTS = {"base.html": "menu"}
# Variabel template yang isinya pesan buatan kode (boleh dicocokkan dengan pola `{}`): nama dasar sebelum filter.
PATTERN_VARS = frozenset(("e", "m", "w", "err", "error", "message", "lock_message", "why", "n.title", "n.body", "n.text"))
_DATE = re.compile(r"(\d{1,2}) ([A-Z][a-z]+) (\d{4})\Z")       # hasil filter tgl_panjang: "3 Desember 2026"


def _tr(text, ctx=None, escaped=False):
    """Terjemahkan satu potongan teks; spasi tepi dipertahankan. Tanpa huruf / tidak ada di katalog → apa adanya.
    escaped: teks berasal dari HTML jadi (sudah di-escape Django) — coba juga bentuk tanpa escape, hasilnya di-escape."""
    core = text.strip()
    if not core or not _LETTER.search(core):
        return text
    key = " ".join(core.split())
    out = translation.pgettext(ctx, key) if ctx else key
    if out == key:
        out = translation.gettext(key)
    if out == key and escaped and "&" in key:
        plain = _html.unescape(key)
        found = translation.gettext(plain)
        if found != plain:
            out = _html.escape(found)
    if out == key:
        return text
    i = text.index(core[0])
    return text[:i] + out + text[i + len(core):]


def translate_source(src, wrap_vars=True, ctx=None, escaped=False):
    """Terjemahkan teks statis sebuah sumber template dan (wrap_vars) beri `|tr` pada `{{ variabel }}` yang berada di
    teks halaman. Tag template, isi <script>/<style>/<textarea>, dan nama/nilai atribut lain tidak diubah."""
    def attrs(chunk):
        return _ATTR.sub(lambda m: f'{m.group(1)}="{_tr(m.group(2), ctx, escaped)}"', chunk)

    parts = _TAG.split(src)
    out = []
    in_tag = False          # sedang di dalam <…> (bisa melintasi tag template)
    raw = None              # "script"/"style": lewati sampai tag penutupnya
    block = 0               # di dalam {% blocktrans %}…{% endblocktrans %}
    for n, part in enumerate(parts):
        if n % 2:           # tag template
            if part.startswith("{%"):
                name = part[2:-2].split()[:1]
                if name and name[0] in ("blocktrans", "blocktranslate"):
                    block += 1
                elif name and name[0] in ("endblocktrans", "endblocktranslate"):
                    block -= 1
            elif (wrap_vars and part.startswith("{{") and not in_tag and not raw and not block
                  and not _NO_TR.search(part)):
                expr = part[2:-2].strip()
                base = expr.split("|", 1)[0].strip()
                system = base in PATTERN_VARS or base.endswith(("_message", ".message", ".error"))
                part = "{{ " + expr + ('|tr:"p" }}' if system else "|tr }}")
            out.append(part)
            continue
        if block:
            out.append(part)
            continue
        buf, i, size = [], 0, len(part)
        while i < size:
            if raw:
                j = part.lower().find("</" + raw, i)
                if j < 0:
                    buf.append(part[i:])
                    break
                buf.append(part[i:j])
                i, raw = j, None
            elif in_tag:
                j = part.find(">", i)
                chunk = part[i:] if j < 0 else part[i:j + 1]
                buf.append(attrs(chunk))
                if j < 0:
                    break
                i, in_tag = j + 1, False
            else:
                j = part.find("<", i)
                buf.append(_tr(part[i:] if j < 0 else part[i:j], ctx, escaped))
                if j < 0:
                    break
                m = _RAW.match(part, j)
                i, in_tag = j, True
                if m:       # tag pembuka <script>/<style>: atributnya diproses sebagai tag, isinya dilewati
                    k = part.find(">", j)
                    if k < 0:
                        buf.append(attrs(part[j:]))
                        raw = m.group(1).lower()
                        in_tag = False
                        break
                    buf.append(attrs(part[j:k + 1]))
                    i, in_tag, raw = k + 1, False, m.group(1).lower()
        out.append("".join(buf))
    return "".join(out)


def _wanted(name):
    return name not in DOCUMENTS and name not in SEPARATE


class _TranslateMixin:
    def get_contents(self, origin):
        src = super().get_contents(origin)
        if translation.get_language() != DEFAULT and _wanted(origin.template_name):
            return translate_source(src, ctx=CONTEXTS.get(origin.template_name))
        return src


def translate_html(html):
    """Terjemahkan HTML jadi (mis. widget form): teks <option>/<label> dan atribut placeholder/title. Nilai input dan
    isi <textarea> tidak disentuh."""
    return translate_source(html, wrap_vars=False, escaped=True)


@lru_cache(maxsize=4)
def _patterns(lang):
    """Pola dari katalog: msgid berisi `{}` → [(regex, msgstr, panjang, potongan literal)] per kata pertama (pola yang
    diawali `{}`: kunci "")."""
    mo = Path(settings.BASE_DIR) / "locale" / lang / "LC_MESSAGES" / "django.mo"
    table = {}
    if not mo.exists():
        return table
    with mo.open("rb") as fh:
        catalog = _gettext.GNUTranslations(fh)._catalog
    for msgid, msgstr in catalog.items():
        if not isinstance(msgid, str) or "{}" not in msgid or "\x04" in msgid or not msgstr:
            continue
        lits = msgid.split("{}")
        if sum(len(x.strip()) for x in lits) < 4:          # terlalu umum untuk dicocokkan dengan aman
            continue
        rx = "(.+?)".join(r"\s+".join(re.escape(w) for w in lit.split(" ")) for lit in lits)
        first = lits[0].split()
        words = tuple(w for lit in lits for w in lit.split())
        table.setdefault(first[0] if first else "", []).append((re.compile(rx + r"\Z", re.S), msgstr, len(msgid), words))
    for rows in table.values():
        rows.sort(key=lambda r: -r[2])
    return table


def _in_order(words, key):
    """Saringan murah (linear) sebelum regex: semua kata literal pola muncul berurutan di teks."""
    pos = 0
    for w in words:
        pos = key.find(w, pos)
        if pos < 0:
            return False
        pos += len(w)
    return True


def tr_text(text, patterns=False):
    """Terjemahkan teks polos dari kode Python: cocok persis di katalog; tanggal panjang ("3 Desember 2026"); dan —
    hanya bila `patterns` (pesan sistem) — pola `{}` dari katalog. Selain itu apa adanya."""
    core = text.strip()
    if not core or len(core) > 600 or not _LETTER.search(core):
        return text
    key = " ".join(core.split())
    out = translation.gettext(key)
    if out == key:
        if " " not in key:
            return text
        out = None
        m = _DATE.match(key)
        if m:
            month = translation.gettext(m.group(2))
            out = f"{m.group(1)} {month} {m.group(3)}" if month != m.group(2) else None
        elif patterns and len(key) <= 300:
            table = _patterns(translation.get_language())
            for row in (*table.get(key.split(" ", 1)[0], ()), *table.get("", ())):
                if not _in_order(row[3], key):
                    continue
                m = row[0].match(key)
                if m:
                    groups = [tr_text(g) for g in m.groups()]
                    out = re.sub(r"\{(\d+)\}", lambda x: groups[int(x.group(1))] if int(x.group(1)) < len(groups)
                                 else x.group(0), row[1])
                    break
        if out is None:
            return text
    i = text.index(core[0])
    return text[:i] + out + text[i + len(core):]


def tr_value(value, mode=None):
    """Isi filter `|tr` (core/templatetags/i18n_tr.py). mode "p": variabel pesan sistem → pola `{}` ikut dicoba."""
    if translation.get_language() == DEFAULT or value is None or isinstance(value, (bool, int, float)):
        return value
    patterns = mode == "p"
    if isinstance(value, Promise):
        value = str(value)
    elif not isinstance(value, str):
        if hasattr(value, "__html__"):                       # BoundField, ErrorList, …
            from django.forms.models import ModelChoiceField
            if isinstance(getattr(value, "field", None), ModelChoiceField):
                return value                                 # pilihan = data master (nama pelanggan, kategori): apa adanya
            value = mark_safe(value.__html__())
        elif isinstance(value, BaseException) or (hasattr(value, "message") and hasattr(value, "level")):
            value, patterns = str(value), True               # PermissionDenied di 403.html, pesan kilat
        else:
            return value
    if isinstance(value, SafeData):
        return mark_safe(translate_html(value) if "<" in value else tr_text(value, patterns))
    return tr_text(value, patterns)


class FilesystemLoader(_TranslateMixin, filesystem.Loader):
    pass


class AppDirectoriesLoader(_TranslateMixin, app_directories.Loader):
    pass


class CachedLoader(cached.Loader):
    """Cache template terpisah per bahasa (sumbernya berbeda)."""

    def cache_key(self, template_name, skip=None):
        return f"{translation.get_language()}:{super().cache_key(template_name, skip)}"


class LanguageMiddleware:
    """Aktifkan bahasa tampilan (settings.UI_LANGUAGE — Inggris; saat tes: teks sumber) untuk tiap permintaan."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        lang = settings.UI_LANGUAGE
        translation.activate(lang)
        request.LANGUAGE_CODE = lang
        try:
            return self.get_response(request)
        finally:
            translation.deactivate()


_JS_T = re.compile(r"""\btf?\(\s*(["'])((?:\\.|(?!\1).)*)\1""")


@lru_cache(maxsize=1)
def _js_keys():
    keys = set()
    for path in sorted((Path(settings.BASE_DIR) / "static" / "js").glob("*.js")):
        for m in _JS_T.finditer(path.read_text(encoding="utf-8")):
            keys.add(m.group(2).replace("\\'", "'").replace('\\"', '"'))
    return tuple(sorted(keys))


def js_catalog():
    """Kamus JSON untuk `t("…")` di JavaScript — kosong bila bahasa aktif Indonesia."""
    if translation.get_language() == DEFAULT:
        return ""
    def one(k):                                   # msgctxt "js" lebih dulu (mis. tombol "Selesai" = Done, bukan status)
        out = translation.pgettext("js", k)
        return translation.gettext(k) if out == k else out

    pairs = {k: one(k) for k in _js_keys()}
    return json.dumps({k: v for k, v in pairs.items() if v != k}, ensure_ascii=False).replace("<", "\\u003c")
