from django import forms

from fees.forms import DateInput

from .models import CardDesign, Exam, GradeBand, GradeScale, Paper


class ExamForm(forms.ModelForm):
    class Meta:
        model = Exam
        fields = ["name", "classes", "start_date", "marks_deadline", "scale", "pass_percent", "tie_rule", "tie_subject", "rank_failed",
                  "centre", "hold", "hold_fee", "instructions"]
        widgets = {"start_date": DateInput(), "marks_deadline": DateInput(), "classes": forms.CheckboxSelectMultiple, "instructions": forms.Textarea(attrs={"rows": 5})}

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.year = year
        self.fields["classes"].help_text = ""

    def clean(self):
        data = super().clean()
        if data.get("tie_rule") == Exam.SUBJECT and not data.get("tie_subject"):
            self.add_error("tie_subject", "Choose the subject that breaks a tie.")
        if data.get("hold") == "FEE" and not data.get("hold_fee"):
            self.add_error("hold_fee", "Choose the exam fee.")
        if data.get("name") and Exam.objects.filter(year=self.year, name__iexact=data["name"]).exclude(pk=self.instance.pk).exists():
            self.add_error("name", "This year already has an exam with this name.")
        return data


class PaperForm(forms.ModelForm):
    class Meta:
        model = Paper
        fields = ["subject", "date", "start", "end", "max_internal", "max_practical", "max_external", "pass_marks", "pass_external"]
        widgets = {"date": DateInput(), "start": forms.TimeInput(format="%H:%M", attrs={"type": "time"}), "end": forms.TimeInput(format="%H:%M", attrs={"type": "time"})}

    def clean(self):
        d = super().clean()
        if self.errors or d.get("DELETE"):
            return d
        most = d["max_internal"] + d["max_practical"] + d["max_external"]
        if not most:
            self.add_error("max_external", "Give at least one maximum.")
        elif d["pass_marks"] > most:
            self.add_error("pass_marks", f"More than the maximum of {most}.")
        elif d["pass_external"] > d["max_external"]:
            self.add_error("pass_external", "More than the external maximum.")
        if d.get("start") and d.get("end") and d["end"] <= d["start"]:
            self.add_error("end", "Must be after the start.")
        if bool(d.get("start")) != bool(d.get("end")):
            self.add_error("end", "Give both times.")
        return d


PaperSet = forms.inlineformset_factory(Exam, Paper, form=PaperForm, extra=0)
BandSet = forms.inlineformset_factory(GradeScale, GradeBand, fields=["grade", "start"], extra=2)
DesignForm = forms.modelform_factory(CardDesign, fields="__all__", widgets={"color": forms.TextInput(attrs={"type": "color"})})
