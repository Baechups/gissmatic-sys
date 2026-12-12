"""URL gambar kop & footer surat untuk tampilan web dan PDF."""
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

from .models import CompanySetting


def letterhead_files():
    """Path file kop & footer (untuk dokumen Word): upload di Pengaturan, kalau tidak ada gambar bawaan."""
    co = CompanySetting.get()
    out = {}
    for key, field, default in (("kop_header", "letterhead_header", "img/kop-header.jpg"),
                                ("kop_footer", "letterhead_footer", "img/kop-footer.jpg")):
        f = getattr(co, field)
        path = Path(settings.MEDIA_ROOT) / f.name if f and f.name else None
        if not (path and path.exists()):
            path = Path(finders.find(default) or Path(settings.STATIC_ROOT) / default)
        out[key] = path if path.exists() else None
    return out


def letterhead(for_pdf=False):
    co = CompanySetting.get()
    out = {}
    for key, field, default in (("kop_header", "letterhead_header", "img/kop-header.jpg"),
                                ("kop_footer", "letterhead_footer", "img/kop-footer.jpg")):
        f = getattr(co, field)
        if f and f.name and (Path(settings.MEDIA_ROOT) / f.name).exists():
            out[key] = (Path(settings.MEDIA_ROOT) / f.name).as_uri() if for_pdf else settings.MEDIA_URL + f.name
        elif for_pdf:
            path = finders.find(default) or str(Path(settings.STATIC_ROOT) / default)
            out[key] = Path(path).as_uri() if path and Path(path).exists() else ""
        else:
            out[key] = static(default)
    # Kepala dokumen gaya baru (documents/_m_top.html): logo + lencana partner + data perusahaan
    for key, f in (("doc_logo", co.logo), ("doc_badges", co.doc_badges)):
        ok = f and f.name and (Path(settings.MEDIA_ROOT) / f.name).exists()
        out[key] = "" if not ok else ((Path(settings.MEDIA_ROOT) / f.name).as_uri() if for_pdf else settings.MEDIA_URL + f.name)
    out["doc_co"] = co
    return out
