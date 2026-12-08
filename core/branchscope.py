"""Filter daftar dokumen per cabang (?branch=<id>) dan batas cabang untuk data penjualan & penawaran."""
from django.core.exceptions import PermissionDenied

from .models import Branch
from .permissions import ADMIN, FINANCE, OWNER, user_roles


def branch_filter(request, qs, field="branch"):
    b = request.GET.get("branch", "")
    if b == "none":
        qs = qs.filter(**{f"{field}__isnull": True})
    elif b.isdigit():
        qs = qs.filter(**{f"{field}_id": int(b)})
    else:
        b = ""
    return qs, {"branch": b, "branches": Branch.objects.all()}


def sales_locked(user):
    """Data penjualan: Owner/Admin/Super finance boleh semua cabang (False); selain itu hanya cabangnya sendiri (True)."""
    r = user_roles(user)
    if user.is_superuser or {OWNER, ADMIN} & r:
        return False
    return not (FINANCE in r and getattr(user, "super_finance", False))


def sales_scope(user, qs, field="branch"):
    """Batasi queryset penjualan ke cabang user (user tanpa cabang: tidak melihat apa pun)."""
    if not sales_locked(user):
        return qs
    if not user.branch_id:
        return qs.none()
    return qs.filter(**{f"{field}_id": user.branch_id})


def sales_branch_filter(request, qs, field="branch"):
    """branch_filter + kunci cabang untuk Sales: Sales satu cabang tidak bisa melihat cabang lain."""
    user = request.user
    if not sales_locked(user):
        return branch_filter(request, qs, field)
    qs = sales_scope(user, qs, field)
    return qs, {"branch": str(user.branch_id or ""), "branch_locked": True,
                "branches": Branch.objects.filter(pk=user.branch_id)}


def check_sale_branch(user, obj):
    """403 bila penjualan/penawaran (obj.branch_id) milik cabang lain."""
    if sales_locked(user) and (not user.branch_id or obj.branch_id != user.branch_id):
        raise PermissionDenied("Data ini milik cabang lain.")
