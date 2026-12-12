from django import forms

from .models import CompanySetting


class StyledMixin:
    def _style(self):
        for name, f in self.fields.items():
            w = f.widget
            if isinstance(w, (forms.CheckboxInput,)):
                w.attrs.setdefault("class", "checkbox")
            elif isinstance(w, forms.CheckboxSelectMultiple):
                pass
            else:
                cls = "input"
                if isinstance(w, forms.Select):
                    cls = "input select"
                w.attrs["class"] = (w.attrs.get("class", "") + " " + cls).strip()
            # Grup centang (pilih satu atau lebih) divalidasi di server; atribut HTML "required"
            # pada setiap kotak akan memaksa semua kotak dicentang.
            if f.required and not isinstance(w, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                w.attrs.setdefault("required", "required")


class StyledForm(StyledMixin, forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class StyledModelForm(StyledMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class TimeInput(forms.TimeInput):
    input_type = "time"

    def __init__(self, **kwargs):
        super().__init__(format="%H:%M", **kwargs)


class CompanySettingForm(StyledModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "usd_rate" in self.fields:
            self.fields["usd_rate"].required = False

    def clean_usd_rate(self):
        """Kurs EUR → USD kosong = tetap nilai tersimpan."""
        return self.cleaned_data.get("usd_rate") or self.instance.usd_rate

    class Meta:
        model = CompanySetting
        fields = ["name", "address", "phone", "email", "website", "uen", "gst_reg_no", "logo", "bank_info",
                  "payment_notes", "letterhead_header", "letterhead_footer", "doc_badges", "quotation_next_number",
                  "quotation_city", "eur_rate", "usd_rate", "price_level_step", "default_price_up", "default_price_level", "default_price_minus",
                  "price_factor", "price_round_to", "warranty_months",
                  "receipt_stock_cutoff"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "bank_info": forms.Textarea(attrs={"rows": 3}),
            "payment_notes": forms.Textarea(attrs={"rows": 3}),
            "receipt_stock_cutoff": DateInput(),
        }

    stamp = forms.FileField(label="Unggah stempel", required=False,
                            help_text="Foto/scan stempel di kertas putih (PNG/JPG, maks. 3 MB). Latar putih otomatis dihapus.")
    remove_stamp = forms.BooleanField(label="Hapus stempel", required=False)

    def clean_stamp(self):
        f = self.cleaned_data.get("stamp")
        if not f:
            return None
        from accounts.signature import process_stamp
        return process_stamp(f)

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("stamp"):
            obj.stamp_data = self.cleaned_data["stamp"]
        elif self.cleaned_data.get("remove_stamp"):
            obj.stamp_data = ""
        if commit:
            obj.save()
        return obj

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "size") and logo.size > 1024 * 1024:
            raise forms.ValidationError("Ukuran logo maksimal 1 MB.")
        return logo


class ReasonForm(StyledForm):
    reason = forms.CharField(label="Alasan", min_length=5, widget=forms.Textarea(attrs={"rows": 2}))
