from django.db import migrations, models

# Back-fill already-released rows with the same rule promote_staged_to_released() now uses:
#   human release -> spectrum of the latest human classification
#   auto release  -> spectrum of the latest pipeline_classification_global row
#   otherwise     -> the target's most recent spectrum
# Raw SQL because the unmanaged tables' migration state predates their FK columns.
BACKFILL_SQL = """
UPDATE public_classification pc
   SET tides_specid = COALESCE(
         CASE WHEN pc.source = 'human' THEN
           (SELECT h.tides_specid FROM human_classifications h
             WHERE h.tides_id = pc.tides_id ORDER BY h.created DESC LIMIT 1)
         ELSE
           (SELECT g.tides_specid FROM pipeline_classification_global g
             WHERE g.tides_id = pc.tides_id ORDER BY g.id DESC LIMIT 1)
         END,
         (SELECT s.tides_specid FROM tides_spec s
           WHERE s.tides_id = pc.tides_id
           ORDER BY s.obs_date DESC NULLS LAST, s.tides_specid DESC LIMIT 1))
 WHERE pc.tides_specid IS NULL;

UPDATE public_classification pc
   SET snr = COALESCE(pc.snr, s.snr),
       obs_date = COALESCE(pc.obs_date, s.obs_date)
  FROM tides_spec s
 WHERE s.tides_specid = pc.tides_specid
   AND (pc.snr IS NULL OR pc.obs_date IS NULL);
"""

REQUIRED_TABLES = {'public_classification', 'human_classifications',
                   'pipeline_classification_global', 'tides_spec'}


def backfill(apps, schema_editor):
    conn = schema_editor.connection
    # On a fresh install the unmanaged tables are created after `migrate`; nothing to back-fill then.
    if not REQUIRED_TABLES.issubset(set(conn.introspection.table_names())):
        return
    with conn.cursor() as cur:
        cur.execute(BACKFILL_SQL)


class Migration(migrations.Migration):

    dependencies = [
        ('custom_code', '0009_tidesclass_public_name'),
    ]

    operations = [
        migrations.AddField(
            model_name='publicclassification',
            name='tides_specid',
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='publicclassification',
            name='snr',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='publicclassification',
            name='obs_date',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
