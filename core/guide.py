"""Halaman Panduan: isi dari templates/core/guide_content_en.html (bahasa Inggris, disunting langsung);
daftar isi & versi dibaca dari file itu, bagian untuk peran user ditandai."""
import re
from functools import lru_cache

from django.conf import settings

from .permissions import ADMIN, FINANCE, GUDANG, OWNER, ROLE_CHOICES, SALES, user_roles

CONTENT = settings.BASE_DIR / "templates" / "core" / "guide_content_en.html"
TEMPLATE = "core/guide_content_en.html"
ROLE_SECTION = {SALES: "sales", GUDANG: "gudang", FINANCE: "finance-dan-super-finance",
                ADMIN: "admin-dan-owner", OWNER: "admin-dan-owner"}


@lru_cache(maxsize=4)
def _parse(path, mtime):
    text = path.read_text(encoding="utf-8")
    toc = [(sid, re.sub(r"<[^>]+>", "", title)) for sid, title in
           re.findall(r'<section class="g-sec" id="([^"]+)">\s*<h2>(.*?)</h2>', text)]
    m = re.search(r"(?:sesuai versi|matches version) (v\d+(?:\.\d+)+)", text)
    return toc, m.group(1) if m else ""


def toc_and_version():
    return _parse(CONTENT, CONTENT.stat().st_mtime)


def for_user(user):
    """(daftar isi [{id, title, mine}], versi, label peran, bagian untuk user [{id, title}])."""
    toc, version = toc_and_version()
    roles = user_roles(user)
    labels = [label for code, label in ROLE_CHOICES if code in roles]
    mine = {ROLE_SECTION[r] for r in roles if r in ROLE_SECTION}
    items = [{"id": sid, "title": t, "mine": sid in mine} for sid, t in toc]
    yours = [{"id": i["id"], "title": i["title"]} for i in items if i["mine"]]
    return items, version, labels, yours
