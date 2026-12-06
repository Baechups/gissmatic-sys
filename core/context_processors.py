from django.utils.functional import SimpleLazyObject

from .models import Branch, CompanySetting
from .permissions import CAPABILITIES, can, user_roles


_CAP_KEYS = {k.replace(".", "_"): k for k in CAPABILITIES}   # caps.supplier_po_manage → "supplier_po.manage"


class _Caps:
    def __init__(self, user):
        self.user = user

    def __getitem__(self, key):
        key = _CAP_KEYS.get(key)
        if key is None:
            return False
        return can(self.user, key)

    def __contains__(self, key):
        return self[key]


def app_context(request):
    from .i18n import DEFAULT, js_catalog
    lang = getattr(request, "LANGUAGE_CODE", DEFAULT)
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {"lang": lang}
    return {
        "caps": _Caps(user),
        "lang": lang,
        "js_catalog": js_catalog(),           # kamus t("…") untuk JavaScript; kosong bila Indonesia
        "my_roles": user_roles(user),
        "company_name": CompanySetting.get().name,
        # satu cabang (Gissmatic): pilihan/penyaring cabang di halaman disembunyikan
        "multi_branch": SimpleLazyObject(lambda: Branch.objects.count() > 1),
        "followup_counts": SimpleLazyObject(lambda: _followup_counts(user)),
        "finance_due": SimpleLazyObject(lambda: _finance_due(user)),
        "po_waiting": SimpleLazyObject(lambda: _po_waiting(user)),
        "reminder_count": SimpleLazyObject(lambda: _reminder_count(user)),
        "chat_unread": SimpleLazyObject(lambda: _chat_unread(user)),
    }


def _chat_unread(user):
    """Badge ikon chat: pesan orang lain yang belum dibaca di semua ruang user (v1.10.90)."""
    from .chat import badge
    return badge(user)


def _reminder_count(user):
    """Badge lonceng: notifikasi belum dibaca + pengingat piutang hari ini (H-3 s/d hari H, lalu tiap 7 hari)."""
    from .notify import badge
    return badge(user)


def _po_waiting(user):
    """Jumlah PO supplier yang menunggu approval user ini (badge menu Pembelian, v1.10.32)."""
    if not can(user, "supplier_po.approve"):
        return 0
    from finance.services import waiting_for
    return waiting_for(user).count()


def _finance_due(user):
    """Jumlah tagihan belum lunas yang jatuh tempo ≤ 3 hari lagi atau sudah lewat (badge menu Finance)."""
    if not can(user, "finance.manage"):
        return 0
    import datetime as dt

    from django.utils import timezone

    from core.branchscope import sales_scope
    from finance.services import open_bills
    return sales_scope(user, open_bills()).filter(due_date__lte=timezone.localdate() + dt.timedelta(days=3)).count()


def _followup_counts(user):
    """Jumlah penawaran yang perlu di-follow up (badge menu). Hanya dihitung bila template memakainya."""
    if not can(user, "sales.manage"):
        return {}
    from quotations.followup import counts
    return counts(user)
