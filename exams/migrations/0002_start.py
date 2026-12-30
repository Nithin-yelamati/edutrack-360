from django.db import migrations

BANDS = [("A1", 91), ("A2", 81), ("B1", 71), ("B2", 61), ("C1", 51), ("C2", 41), ("D", 35), ("E", 0)]


def start(apps, schema_editor):
    scale, new = apps.get_model("exams", "GradeScale").objects.get_or_create(name="A1 to E")
    if new:
        for grade, low in BANDS:
            apps.get_model("exams", "GradeBand").objects.create(scale=scale, grade=grade, start=low)


class Migration(migrations.Migration):
    dependencies = [("exams", "0001_initial")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
