from django.db import migrations, models


class Migration(migrations.Migration):
    """
    State-only: TidesClass is unmanaged, so Django runs no SQL here.
    The column is added by tides-db-scripts/patch_006_tidesclass_public_name.sql.
    """

    dependencies = [
        ('custom_code', '0008_host_z_tag'),
    ]

    operations = [
        migrations.AddField(
            model_name='tidesclass',
            name='public_name',
            field=models.CharField(blank=True, max_length=50, null=True),
        ),
    ]
