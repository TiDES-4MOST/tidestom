from django.db import migrations


def create_host_z_tag(apps, schema_editor):
    Tag = apps.get_model('custom_code', 'Tag')
    Tag.objects.update_or_create(
        name='host z',
        defaults={
            'description': 'Redshift is measured from host-galaxy lines',
            'is_system': False,
            'is_clickable': True,
            'is_active': True,
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ('custom_code', '0007_public_classification'),
    ]

    operations = [
        migrations.RunPython(create_host_z_tag, reverse_code=migrations.RunPython.noop),
    ]
