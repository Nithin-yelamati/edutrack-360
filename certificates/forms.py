from django import forms

from fees.forms import DateInput

from .models import Branch, CertType, DeskSettings, StaffInfo, StudentInfo
from .services import FIELD, known


class InfoForm(forms.ModelForm):
    class Meta:
        model = StudentInfo
        fields = ["dob", "gender", "father", "mother", "admitted_on", "admitted_class", "blood", "emergency", "address", "name_te", "name_hi", "branch"]
        widgets = {"dob": DateInput(), "admitted_on": DateInput()}

    def __init__(self, *args, extras=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.extras = extras
        for n, label in enumerate(extras, 1):
            self.fields[f"x{n}"] = forms.CharField(max_length=120, required=False, label=label, initial=self.instance.extra.get(label, ""))
        if Branch.objects.count() < 2:
            del self.fields["branch"]

    def clean(self):
        data = super().clean()
        if data.get("dob") and data.get("admitted_on") and data["dob"] >= data["admitted_on"]:
            self.add_error("dob", "Must be before the date of admission.")
        return data

    def save(self, commit=True):
        self.instance.extra = self.instance.extra | {label: self.cleaned_data[f"x{n}"] for n, label in enumerate(self.extras, 1)}
        return super().save(commit)


class TypeForm(forms.ModelForm):
    class Meta:
        model = CertType
        fields = ["name", "code", "title_en", "title_te", "title_hi", "en", "te", "hi", "border", "color", "align", "title_size", "text_size", "landscape", "show_logo",
                  "show_photo", "show_seal", "sign_left", "sign_right", "needs_approval", "parents_ask", "parents_download", "current_only", "active"]
        widgets = {k: forms.Textarea(attrs={"rows": 9}) for k in ("en", "te", "hi")} | {"color": forms.TextInput(attrs={"type": "color"})}

    WORDS, LOOK = 8, 19  # where the groups end on the page

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["code"].disabled = True
        if self.instance.is_tc:
            for name in ("needs_approval", "active"):
                self.fields[name].disabled = True

    def clean_title_size(self):
        return min(max(self.cleaned_data["title_size"], 14), 48)

    def clean_text_size(self):
        return min(max(self.cleaned_data["text_size"], 8), 22)

    def clean(self):
        data = super().clean()
        if not any(data.get(k) for k in ("en", "te", "hi")):
            self.add_error("en", "Write the wording in at least one language.")
        for key in ("en", "te", "hi"):
            wrong = [f for f in FIELD.findall(data.get(key) or "") if not known(f)]
            if wrong:
                self.add_error(key, "Not a field the system knows: " + ", ".join("{%s}" % w for w in wrong))
        return data


BranchForm = forms.modelform_factory(Branch, fields=["name", "code", "address", "phone", "affiliation"])
DeskForm = forms.modelform_factory(DeskSettings, fields="__all__", widgets={
    "id_color": forms.TextInput(attrs={"type": "color"}), **{k: forms.Textarea(attrs={"rows": 4}) for k in ("extra_fields", "clearance", "id_back")}})
StaffInfoForm = forms.modelform_factory(StaffInfo, fields=["employee_no", "designation", "phone", "blood", "emergency", "branch"])
