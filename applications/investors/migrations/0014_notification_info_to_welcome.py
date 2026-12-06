from django.db import migrations


def forwards(apps, schema_editor):
    """Los avisos informativos se guardaban con template="INFO", que no es un tipo valido."""
    Notification = apps.get_model("investors", "Notification")
    Notification.objects.filter(template="INFO").update(template="WELCOME")


class Migration(migrations.Migration):

    dependencies = [
        ("investors", "0013_recalculate_communication_identifier"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
