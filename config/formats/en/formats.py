"""Tampilan bahasa Inggris: format tanggal tetap seperti Indonesia (hari-bulan-tahun), angka memakai gaya Singapura
(titik desimal, koma ribuan) supaya sama dengan nominal S$ dari core.money."""
from django.conf.locale.id.formats import *  # noqa: F401,F403

DECIMAL_SEPARATOR = "."
THOUSAND_SEPARATOR = ","
NUMBER_GROUPING = 3
