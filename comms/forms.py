from django import forms

from fees.forms import DateInput
from fees.models import UserProfile

from .models import CATEGORIES, Attachment, BookLoan, Guardian, MessageTemplate
from .services import FIELD, KNOWN


class GuardianForm(forms.ModelForm):
    muted = forms.MultipleChoiceField(
        required=False, label="Does not want", widget=forms.CheckboxSelectMultiple,
        choices=[c for c in CATEGORIES if c[0] != "EMERGENCY"], help_text="Emergency messages always go, unless they opt out fully.")

    class Meta:
        model = Guardian
        fields = ["name", "relation", "phone", "language", "is_primary", "muted"]

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        if Guardian.objects.filter(student=self.instance.student, phone=phone).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another contact of this student already has this number.")
        return phone


class TemplateForm(forms.ModelForm):
    class Meta:
        model = MessageTemplate
        fields = ["category", "name", "en", "te", "hi", "meta_name"]
        widgets = {k: forms.Textarea(attrs={"rows": 7}) for k in ("en", "te", "hi")}

    def __init__(self, *args, allowed, admin, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [c for c in CATEGORIES if c[0] in allowed]
        if not admin:
            del self.fields["meta_name"]

    def clean(self):
        data = super().clean()
        if not any(data.get(k) for k in ("en", "te", "hi")):
            self.add_error("en", "Write the message in at least one language.")
        for key in ("en", "te", "hi"):
            wrong = [f for f in FIELD.findall(data.get(key) or "") if f not in KNOWN]
            if wrong:
                self.add_error(key, "Not a field the system knows: " + ", ".join("{%s}" % w for w in wrong))
        return data


class LoanForm(forms.ModelForm):
    class Meta:
        model = BookLoan
        fields = ["book", "due_on"]
        widgets = {"due_on": DateInput()}


class StaffForm(forms.Form):
    first_name = forms.CharField(max_length=150, label="Name")
    username = forms.RegexField(r"^[\w.@+-]+$", max_length=150, label="Username")
    role = forms.ChoiceField(choices=[r for r in UserProfile.ROLES if r[0] != UserProfile.PARENT], label="Role", initial=UserProfile.STAFF,
                             help_text="Accountants also see students and payments. Office staff and teachers do not.")
    categories = forms.MultipleChoiceField(
        required=False, choices=CATEGORIES, widget=forms.CheckboxSelectMultiple, label="May prepare messages about",
        help_text="Attendance and Library also open those pages.")
    can_send = forms.BooleanField(required=False, label="May press Send",
                                  help_text="Without this, they prepare messages and someone else sends them.")
    certificates = forms.TypedChoiceField(coerce=int, initial=0, required=False, empty_value=0, choices=UserProfile._meta.get_field("certificates").choices, label="Certificates and ID cards")
    is_active = forms.BooleanField(required=False, initial=True, label="Login works")


def read_attachment(upload, user):
    """Checks the real contents of a file, not only its name."""
    if not upload:
        return None
    if upload.size > 5 * 1024 * 1024:
        raise forms.ValidationError("The file is larger than 5 MB.")
    data = upload.read()
    for start, mime in ((b"%PDF-", "application/pdf"), (b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n", "image/png")):
        if data.startswith(start):
            return Attachment.objects.create(name=upload.name[-120:], mime=mime, data=data, created_by=user)
    raise forms.ValidationError("Attach a PDF, JPG or PNG file.")
