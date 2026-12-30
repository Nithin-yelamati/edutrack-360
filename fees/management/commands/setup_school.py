from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction

from fees import services as s
from fees.models import AcademicYear, FeeCategory, InstallmentPlan, SchoolClass, SchoolSettings, today

CATEGORIES = [  # name, billing, compulsory, new admissions only
    ("Admission", "ONCE", True, True), ("Tuition", "SPLIT", True, False), ("Books", "ONCE", True, False),
    ("Uniform", "ONCE", True, False), ("Examination", "SPLIT", True, False), ("Activity", "SPLIT", False, False),
    ("Transport", "SPLIT", False, False),
]
CLASSES = ["Nursery", "LKG", "UKG"] + [str(n) for n in range(1, 11)]


class Command(BaseCommand):
    help = "Create the classes, fee categories, this academic year and the four payment plans. Safe to run again."

    @transaction.atomic
    def handle(self, **options):
        SchoolSettings.load()
        if not SchoolClass.objects.exists():
            for n, name in enumerate(CLASSES):
                SchoolClass.objects.create(name=name, order=n)
        if not FeeCategory.objects.exists():
            for n, (name, billing, compulsory, new_only) in enumerate(CATEGORIES):
                FeeCategory.objects.create(name=name, billing=billing, compulsory=compulsory, new_only=new_only, order=n)
        if not AcademicYear.objects.exists():
            now = today()
            first = now.year if now.month >= 5 else now.year - 1
            year = AcademicYear.objects.create(name=f"{first}-{(first + 1) % 100:02d}", is_current=True,
                                               start_date=date(first, 6, 10), end_date=date(first + 1, 4, 23))
            for key, name in InstallmentPlan.FREQUENCIES[:4]:
                s.create_plan(year, name, key)
        self.stdout.write("Classes, categories, year and payment plans are ready.")
