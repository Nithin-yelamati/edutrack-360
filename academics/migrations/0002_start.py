from django.db import migrations

SUBJECTS = ["Telugu", "Hindi", "English", "Mathematics", "Science", "Social Studies", "Computer"]


def start(apps, schema_editor):
    Subject = apps.get_model("academics", "Subject")
    for n, name in enumerate(SUBJECTS):
        Subject.objects.get_or_create(name=name, defaults={"order": n})


class Migration(migrations.Migration):
    dependencies = [("academics", "0001_initial")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
