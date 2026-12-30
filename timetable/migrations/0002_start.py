from datetime import time

from django.db import migrations

NORMAL = [("Period 1", (9, 0), (9, 45)), ("Period 2", (9, 45), (10, 30)), ("Break", (10, 30), (10, 45)), ("Period 3", (10, 45), (11, 30)),
          ("Period 4", (11, 30), (12, 15)), ("Lunch", (12, 15), (13, 0)), ("Period 5", (13, 0), (13, 45)), ("Period 6", (13, 45), (14, 30)),
          ("Period 7", (14, 30), (15, 15)), ("Period 8", (15, 15), (16, 0))]


def start(apps, schema_editor):
    Bell, Period = apps.get_model("timetable", "Bell"), apps.get_model("timetable", "Period")
    if Bell.objects.exists():
        return
    for name, rows in (("Normal day", NORMAL), ("Saturday", NORMAL[:5])):
        bell = Bell.objects.create(name=name)
        for label, a, b in rows:
            Period.objects.create(bell=bell, name=label, start=time(*a), end=time(*b), is_break=label in ("Break", "Lunch"))


class Migration(migrations.Migration):
    dependencies = [("timetable", "0001_initial")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
