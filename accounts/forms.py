from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from django.utils.translation import gettext_lazy as _

from core.forms import StyledForm, StyledMixin
from core.permissions import OWNER, ROLE_CHOICES

from .models import User


class LoginForm(StyledMixin, AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Nama pengguna")
        self.fields["password"].label = _("Kata sandi")
        self._style()

    error_messages = {
        "invalid_login": _("Nama pengguna atau kata sandi salah."),
        "inactive": "Akun ini tidak aktif.",
    }


class StyledPasswordChangeForm(StyledMixin, PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "Kata sandi lama"
        self.fields["new_password1"].label = "Kata sandi baru"
        self.fields["new_password2"].label = "Ulangi kata sandi baru"
        self._style()


class UserForm(StyledForm):
    username = forms.RegexField(label="Nama pengguna", max_length=150, regex=r"^[\w.@+-]+$",
                                error_messages={"invalid": "Hanya huruf, angka, dan . @ + - _"})
    full_name = forms.CharField(label="Nama lengkap", max_length=150)
    email = forms.EmailField(label="Email", required=False)
    sales_code = forms.CharField(label="Kode sales", max_length=5, required=False,
                                 help_text="Akhiran nomor penawaran, mis. C.")
    signature_title = forms.CharField(label="Jabatan di surat", max_length=60, required=False,
                                      help_text="Tampil di bawah \"Hormat Kami\", mis. Automation Division.")
    signature = forms.FileField(label="Tanda tangan (gambar)", required=False,
                                help_text="PNG/JPG tanda tangan di kertas putih. Latar putih otomatis dibuat transparan.")
    remove_signature = forms.BooleanField(label="Hapus tanda tangan", required=False)
    branch = forms.ModelChoiceField(label="Cabang", queryset=None, required=False, empty_label="– Tidak ada –",
                                    help_text="Mis. marketing Surabaya / Jakarta. Penawaran & penjualan yang dibuat ditandai cabang ini.")
    roles = forms.MultipleChoiceField(label="Peran", choices=ROLE_CHOICES, widget=forms.CheckboxSelectMultiple,
                                      error_messages={"required": "Pilih minimal satu peran."})
    is_active = forms.BooleanField(label="Aktif", required=False, initial=True)
    super_sales = forms.BooleanField(label="Super sales (boleh hapus penjualan & invoice)", required=False)
    super_finance = forms.BooleanField(label="Super finance (Finance boleh lihat semua cabang)", required=False)
    password = forms.CharField(label="Kata sandi", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), required=False,
                               help_text="Minimal 8 karakter, tidak boleh hanya angka.")

    def __init__(self, *args, instance=None, acting_user=None, **kwargs):
        self.instance = instance
        self.acting_user = acting_user
        super().__init__(*args, **kwargs)
        from core.permissions import user_roles
        if OWNER not in user_roles(acting_user):
            self.fields["roles"].choices = [c for c in ROLE_CHOICES if c[0] != OWNER]
        from core.models import Branch
        self.fields["branch"].queryset = Branch.objects.all()
        if instance is None:
            self.fields["password"].required = True
            self.fields["password"].widget.attrs["required"] = "required"
        else:
            self.fields["password"].help_text = "Kosongkan bila tidak ingin mengganti."

    def clean_signature(self):
        f = self.cleaned_data.get("signature")
        if not f:
            return None
        from .signature import process_signature
        return process_signature(f)

    def clean_username(self):
        u = self.cleaned_data["username"]
        qs = User.objects.filter(username__iexact=u)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Nama pengguna sudah dipakai.")
        return u

    def clean(self):
        data = super().clean()
        pw = data.get("password")
        if pw:
            tmp = self.instance or User(username=data.get("username", ""), full_name=data.get("full_name", ""))
            try:
                password_validation.validate_password(pw, tmp)
            except forms.ValidationError as e:
                self.add_error("password", e)
        return data


class ResetPasswordForm(StyledForm):
    password = forms.CharField(label="Kata sandi baru", widget=forms.PasswordInput)

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        pw = self.cleaned_data["password"]
        password_validation.validate_password(pw, self.user)
        return pw


class ProfileForm(StyledForm):
    signature_title = forms.CharField(label="Jabatan di surat", max_length=60, required=False,
                                      help_text="Tampil di bawah \"Hormat Kami\", mis. Automation Division.")
    signature = forms.FileField(label="Tanda tangan (gambar)", required=False,
                                help_text="Foto/scan tanda tangan di kertas putih (PNG/JPG). Latar putih otomatis dibuat transparan.")
    remove_signature = forms.BooleanField(label="Hapus tanda tangan", required=False)
    default_price_up = forms.CharField(label="Up default saya (%)", required=False, max_length=10)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.models import CompanySetting
        co_up = CompanySetting.get().default_price_up
        self.fields["default_price_up"].help_text = (
            "Otomatis dipakai di penawaran & penjualan baru Anda. Kosongkan = ikut Up perusahaan "
            f"({format(co_up.normalize(), 'f').replace('.', ',')}%).")
        self.fields["default_price_up"].widget.attrs.update({"class": "input num", "inputmode": "decimal",
                                                             "list": "up-list", "autocomplete": "off", "style": "max-width:9rem"})

    def clean_default_price_up(self):
        from pricing.levels import parse_up
        try:
            return parse_up(self.cleaned_data.get("default_price_up"))
        except ValueError as e:
            raise forms.ValidationError(str(e)) from None

    def clean_signature(self):
        f = self.cleaned_data.get("signature")
        if not f:
            return None
        from .signature import process_signature
        return process_signature(f)
