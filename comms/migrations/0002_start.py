from django.db import migrations
from django.utils import timezone

from comms.standard_templates import rows


def start(apps, schema_editor):
    Template, Guardian = apps.get_model("comms", "MessageTemplate"), apps.get_model("comms", "Guardian")
    for row in rows():
        Template.objects.get_or_create(kind=row["kind"], defaults=row | {"approved_at": timezone.now()})
    for student in apps.get_model("fees", "Student").objects.all():
        Guardian.objects.get_or_create(student=student, phone=student.phone, defaults={"name": student.parent_name, "is_primary": True})
    # Accountants could already remind parents about fees, so they keep that.
    apps.get_model("fees", "UserProfile").objects.filter(role="ACCOUNTANT").update(message_categories=["FEES"], can_send=True)


class Migration(migrations.Migration):
    dependencies = [("comms", "0001_initial")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
