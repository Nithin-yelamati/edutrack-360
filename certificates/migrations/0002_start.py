from django.db import migrations
from django.utils import timezone

from certificates.standard import STANDARD
from comms.standard_templates import rows


def start(apps, schema_editor):
    CertType, Template = apps.get_model("certificates", "CertType"), apps.get_model("comms", "MessageTemplate")
    for row in STANDARD:
        CertType.objects.get_or_create(code=row["code"], defaults=row)
    for row in rows():
        Template.objects.get_or_create(kind=row["kind"], defaults=row | {"approved_at": timezone.now()})


class Migration(migrations.Migration):
    dependencies = [("certificates", "0001_initial"), ("comms", "0004_registers")]
    operations = [migrations.RunPython(start, migrations.RunPython.noop)]
