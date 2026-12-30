from django.db import migrations
from django.utils import timezone

from comms.standard_templates import rows


def start(apps, schema_editor):
    """Registers marked before this version count as submitted. Also adds the new standard message."""
    Sheet, seen = apps.get_model("comms", "AttendanceSheet"), set()
    for m in apps.get_model("comms", "Attendance").objects.select_related("enrollment"):
        e = m.enrollment
        key = (e.year_id, e.school_class_id, e.section, m.date)
        if key not in seen:
            seen.add(key)
            Sheet.objects.create(year_id=key[0], school_class_id=key[1], section=key[2], date=key[3], period=0, submitted_by_id=m.marked_by_id)
    Template = apps.get_model("comms", "MessageTemplate")
    for row in rows():
        Template.objects.get_or_create(kind=row["kind"], defaults=row | {"approved_at": timezone.now()})


class Migration(migrations.Migration):
    dependencies = [("comms", "0003_alter_attendance_unique_together_attendance_period_and_more")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
