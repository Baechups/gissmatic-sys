"""Daftar potongan teks template (selain core.i18n.DOCUMENTS) dan teks t("…") JavaScript yang belum ada di katalog bahasa Inggris (v1.10.112).

    python manage.py shell -c "exec(open('scripts/i18n_missing.py', encoding='utf-8').read())"
"""
from pathlib import Path

from django.conf import settings
from django.utils import translation

from core import i18n

seen, missing = set(), []
real = i18n._tr


def spy(text, ctx=None, escaped=False):
    key = " ".join(text.split())
    if key and i18n._LETTER.search(key) and key not in seen:
        seen.add(key)
        if translation.gettext(key) == key:
            missing.append(key)
    return text


with translation.override("en"):
    i18n._tr = spy
    try:
        for path in sorted((Path(settings.BASE_DIR) / "templates").rglob("*.html")):
            name = path.relative_to(Path(settings.BASE_DIR) / "templates").as_posix()
            if i18n._wanted(name):
                i18n.translate_source(path.read_text(encoding="utf-8"))
    finally:
        i18n._tr = real
    for key in i18n._js_keys():
        spy(key)
for key in missing:
    print(key)
print(f"# {len(missing)} belum diterjemahkan dari {len(seen)}")
