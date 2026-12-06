from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core import audit
from core.models import Branch
from core.permissions import OWNER, ROLE_LABELS, capability_required, user_roles
from core.utils import paginate

from .forms import LoginForm, ProfileForm, StyledPasswordChangeForm, UserForm
from .models import User


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        # v1.10.26: tolak dulu bila nama pengguna / IP ini sedang dikunci karena salah berulang (accounts/loginguard.py)
        from . import loginguard
        minutes = loginguard.blocked(request, request.POST.get("username"))
        if minutes:
            # form kosong (tanpa memeriksa kata sandi sama sekali) + pesan kunci
            form = self.get_form_class()(request, initial={"username": request.POST.get("username", "")})
            resp = self.render_to_response(self.get_context_data(form=form, lock_message=(
                f"Terlalu banyak percobaan masuk yang salah. Coba lagi dalam {minutes} menit, "
                "atau hubungi Admin bila lupa kata sandi.")))
            resp.status_code = 429
            return resp
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        from . import loginguard
        if self.request.POST.get("username"):
            loginguard.record_failure(self.request, self.request.POST.get("username"))
        return super().form_invalid(form)

    def form_valid(self, form):
        resp = super().form_valid(form)
        audit.log(form.get_user(), "pengguna.masuk")
        return resp


def password_change(request):
    form = StyledPasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        audit.log(user, "pengguna.ganti_sandi", user)
        messages.success(request, "Kata sandi berhasil diganti.")
        return redirect("dashboard")
    return render(request, "accounts/password_change.html", {"form": form})


def _guard_owner(request, target):
    """Admin non-Owner tidak boleh mengubah akun Owner."""
    if OWNER in user_roles(target) and OWNER not in user_roles(request.user):
        raise PermissionDenied("Hanya Owner yang dapat mengubah akun Owner.")


@capability_required("users.manage")
def user_list(request):
    qs = User.objects.prefetch_related("groups")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(full_name__icontains=q) | Q(email__icontains=q))
    page = paginate(request, qs)
    for u in page:
        u.role_labels = [ROLE_LABELS.get(g.name, g.name) for g in u.groups.all()]
    return render(request, "accounts/user_list.html", {"page": page, "q": q})


@transaction.atomic
def _save_user(request, form, user):
    created = user is None
    d = form.cleaned_data
    if created:
        user = User(username=d["username"])
    before = None if created else {
        "username": user.username, "aktif": user.is_active,
        "peran": sorted(user_roles(user)),
    }
    user.username = d["username"]
    user.full_name = d["full_name"]
    user.sales_code = (d.get("sales_code") or "").strip().upper()
    user.signature_title = (d.get("signature_title") or "").strip()
    sig_changed = False
    if d.get("remove_signature"):
        sig_changed = bool(user.signature_data)
        user.signature_data = ""
    elif d.get("signature"):
        user.signature_data = d["signature"]
        sig_changed = True
    user.email = d.get("email") or ""
    user.super_sales = bool(d.get("super_sales"))
    user.super_finance = bool(d.get("super_finance"))
    old_branch = None if created else user.branch_id
    user.branch = d.get("branch") or Branch.only()     # satu cabang: otomatis cabang itu
    user.is_active = bool(d.get("is_active"))
    if d.get("password"):
        user.set_password(d["password"])
    if user == request.user and not user.is_active:
        raise PermissionDenied("Anda tidak dapat menonaktifkan akun Anda sendiri.")
    user.save()
    roles = d["roles"]
    if OWNER not in user_roles(request.user):
        roles = [r for r in roles if r != OWNER]
    user.groups.set(Group.objects.filter(name__in=roles))
    user._role_cache = None
    if user.branch_id and user.branch_id != old_branch:
        # Dokumen lama milik pengguna ini yang belum bercabang ikut ditandai
        from quotations.models import Quotation
        from sales.models import Sale
        Quotation.objects.filter(created_by=user, branch__isnull=True).update(branch=user.branch)
        Sale.objects.filter(salesperson=user, branch__isnull=True).update(branch=user.branch)
        Sale.objects.filter(salesperson__isnull=True, created_by=user, branch__isnull=True).update(branch=user.branch)
    after = {"username": user.username, "cabang": user.branch.code if user.branch else None, "aktif": user.is_active,
             "super_sales": user.super_sales, "super_finance": user.super_finance, "peran": sorted(roles),
             "sandi_diganti": bool(d.get("password")), "tanda_tangan_diubah": sig_changed}
    audit.log(request.user, "pengguna.buat" if created else "pengguna.ubah", user,
              data={"sebelum": before, "sesudah": after})
    return user


@capability_required("users.manage")
def user_create(request):
    form = UserForm(request.POST or None, request.FILES or None, acting_user=request.user, initial={"is_active": True})
    if request.method == "POST" and form.is_valid():
        u = _save_user(request, form, None)
        messages.success(request, f"Pengguna {u.username} dibuat.")
        return redirect("user_list")
    return render(request, "accounts/user_form.html", {"form": form, "title": "Tambah pengguna"})


@capability_required("users.manage")
def user_edit(request, pk):
    target = get_object_or_404(User, pk=pk)
    _guard_owner(request, target)
    initial = {
        "username": target.username, "full_name": target.full_name, "email": target.email,
        "sales_code": target.sales_code, "signature_title": target.signature_title,
        "roles": list(target.groups.values_list("name", flat=True)), "is_active": target.is_active,
        "branch": target.branch_id,
        "super_sales": target.super_sales, "super_finance": target.super_finance,
    }
    form = UserForm(request.POST or None, request.FILES or None, instance=target, acting_user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        _save_user(request, form, target)
        messages.success(request, f"Pengguna {target.username} diperbarui.")
        return redirect("user_list")
    return render(request, "accounts/user_form.html", {"form": form, "title": f"Ubah pengguna {target.username}", "target": target})


def profile(request):
    """Setiap pengguna dapat mengatur jabatan & tanda tangannya sendiri."""
    u = request.user
    up = u.default_price_up
    form = ProfileForm(request.POST or None, request.FILES or None, initial={
        "signature_title": u.signature_title,
        "default_price_up": format(up.normalize(), "f").replace(".", ",") if up is not None else ""})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        u.signature_title = d.get("signature_title", "").strip()
        changed = False
        if d.get("remove_signature"):
            changed = bool(u.signature_data)
            u.signature_data = ""
        elif d.get("signature"):
            u.signature_data = d["signature"]
            changed = True
        old_up, u.default_price_up = u.default_price_up, d.get("default_price_up")
        u.save(update_fields=["signature_title", "signature_data", "default_price_up"])
        data = {"tanda_tangan_diubah": changed}
        if old_up != u.default_price_up:
            data["up_default"] = [str(old_up) if old_up is not None else None,
                                  str(u.default_price_up) if u.default_price_up is not None else None]
        audit.log(u, "pengguna.profil", u, data=data)
        messages.success(request, "Profil disimpan.")
        return redirect("profile")
    from core import push
    return render(request, "accounts/profile.html", {"form": form, "u": u, "push_key": push.public_key()})
