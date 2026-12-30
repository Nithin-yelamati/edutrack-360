from django import forms

from .models import (
    AcademicYear, Enrollment, FeeCategory, FeeStructure, InstallmentPlan, Payment, PlanSlot,
    SchoolClass, SchoolSettings, Student, today,
)


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class StudentForm(forms.ModelForm):
    language = forms.ChoiceField(choices=[("en", "English"), ("te", "Telugu"), ("hi", "Hindi")], label="Message language")
    consent = forms.BooleanField(required=False, label="The parent has agreed to get WhatsApp messages from the school")

    class Meta:
        model = Student
        fields = ["name", "admission_no", "parent_name", "phone", "active"]
        widgets = {"phone": forms.TextInput(attrs={"inputmode": "numeric", "placeholder": "9876543210"})}

    def clean_name(self):
        return self.cleaned_data["name"].strip()


class EnrollmentForm(forms.ModelForm):
    class Meta:
        model = Enrollment
        fields = ["school_class", "section", "structure", "plan", "is_new", "joined_on"]
        widgets = {"joined_on": DateInput()}
        help_texts = {
            "joined_on": "Only for students who join after the year has started. "
                         "On the monthly plan they pay from that month."
        }

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.year = year
        self.fields["structure"].queryset = FeeStructure.objects.filter(year=year).select_related("school_class")
        self.fields["structure"].required = False
        self.fields["structure"].empty_label = "Standard for the class"
        self.fields["plan"].queryset = InstallmentPlan.objects.filter(year=year)

    def clean(self):
        data = super().clean()
        cls, structure = data.get("school_class"), data.get("structure")
        if cls and structure and structure.school_class_id != cls.id:
            self.add_error("structure", f"{structure} belongs to another class.")
        elif cls and not structure:
            options = FeeStructure.objects.filter(year=self.year, school_class=cls)
            data["structure"] = options.filter(name=FeeStructure.STANDARD).first() or options.first()
            if not data["structure"]:
                self.add_error("school_class", f"{cls} has no fee structure for {self.year}. Add one in Fee setup.")
            else:
                self.instance.structure = data["structure"]
        return data


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["amount", "mode", "reference", "paid_on", "note"]
        labels = {"mode": "Paid by", "paid_on": "Payment date"}
        widgets = {"paid_on": DateInput(), "amount": forms.NumberInput(attrs={"min": 1, "inputmode": "numeric"})}

    def clean_paid_on(self):
        day = self.cleaned_data["paid_on"]
        if day > today():
            raise forms.ValidationError("The payment date cannot be in the future.")
        return day

    def clean(self):
        data = super().clean()
        data["reference"] = (data.get("reference") or "").strip().upper()
        if data.get("mode") in ("UPI", "BANK", "CHEQUE") and not data["reference"]:
            self.add_error("reference", "Enter the UTR, transaction or cheque number.")
        check_reference(self, data.get("mode"), data["reference"])
        return data


def check_reference(form, mode, reference):
    if mode == "UPI" and reference and Payment.objects.filter(
        mode="UPI", reference=reference, status__in=[Payment.PENDING, Payment.CONFIRMED]
    ).exists():
        form.add_error("reference", "This UPI reference number has already been used.")


class ClaimForm(forms.Form):
    """A parent telling the office they have paid by UPI."""
    amount = forms.IntegerField(min_value=1, label="Amount you paid")
    reference = forms.RegexField(
        r"^\s*\d{12}\s*$", label="UPI reference number (UTR)",
        error_messages={"invalid": "The UTR is the 12-digit number shown in your UPI app after paying."},
        widget=forms.TextInput(attrs={"inputmode": "numeric", "placeholder": "12 digits", "autocomplete": "off"}),
    )

    def clean_reference(self):
        return self.cleaned_data["reference"].strip()

    def clean(self):
        data = super().clean()
        check_reference(self, "UPI", data.get("reference"))
        return data


class CategoryForm(forms.ModelForm):
    class Meta:
        model = FeeCategory
        fields = ["name", "billing", "compulsory", "new_only"]


class ClassForm(forms.ModelForm):
    class Meta:
        model = SchoolClass
        fields = ["name", "order"]


class PlanForm(forms.Form):
    name = forms.CharField(max_length=40, label="Plan name")
    frequency = forms.ChoiceField(choices=InstallmentPlan.FREQUENCIES, label="Installments")
    due_day = forms.IntegerField(min_value=1, max_value=28, initial=10, label="Due on day of the month")


SlotFormSet = forms.inlineformset_factory(
    InstallmentPlan, PlanSlot, fields=["label", "due_date", "share"], widgets={"due_date": DateInput()}, extra=1
)


class YearForm(forms.ModelForm):
    class Meta:
        model = AcademicYear
        fields = ["name", "start_date", "end_date"]
        widgets = {"start_date": DateInput(), "end_date": DateInput()}

    copy_from = forms.ModelChoiceField(
        AcademicYear.objects.all(), required=False, label="Copy fees and plans from", empty_label="Start empty"
    )
    increase = forms.DecimalField(
        min_value=0, max_value=100, initial=0, required=False, label="Raise all fees by (%)"
    )
    promote = forms.BooleanField(required=False, initial=True, label="Move students up to the next class")

    def clean(self):
        data = super().clean()
        if data.get("start_date") and data.get("end_date") and data["end_date"] <= data["start_date"]:
            self.add_error("end_date", "The year must end after it starts.")
        return data


class SettingsForm(forms.ModelForm):
    class Meta:
        model = SchoolSettings
        fields = ["name", "address", "phone", "email", "upi_id", "upi_name", "receipt_prefix", "reminder_language",
                  "library_fine", "min_attendance", "leave_counts", "message_cost"]
