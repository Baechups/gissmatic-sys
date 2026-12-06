"""Filter `|tr` (v1.10.113): terjemahkan teks dari kode Python saat tampil — dipasang otomatis oleh pemuat template
(core/i18n.py) pada `{{ variabel }}` di teks halaman bila bahasa user bukan Indonesia. Terdaftar sebagai builtin."""
from django import template

from core.i18n import tr_value

register = template.Library()
register.filter("tr", tr_value)
