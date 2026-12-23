from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('custom_code', '0008_host_z_tag'),
    ]

    operations = [
        migrations.CreateModel(
            name='TnsName',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tns_url', models.CharField(max_length=200)),
                ('tns_name', models.CharField(max_length=50)),
                ('source', models.CharField(choices=[('survey_identifiers', 'Ingest survey identifiers'), ('cone_search', 'TNS cone search')], max_length=30)),
                ('found_at', models.DateTimeField(auto_now_add=True)),
                # db_constraint=False: targets may live on a separate DB (as PublicClassification)
                ('tides', models.ForeignKey(db_column='tides_id', db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='tns_names', to='custom_code.TidesTarget')),
            ],
            options={'db_table': 'tides_tns_name'},
        ),
        migrations.AddConstraint(
            model_name='tnsname',
            constraint=models.UniqueConstraint(fields=('tides', 'tns_url'), name='unique_tns_name_per_server'),
        ),
        migrations.CreateModel(
            name='TnsReport',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('mode', models.CharField(max_length=10)),
                ('tns_url', models.CharField(max_length=200)),
                ('tns_name', models.CharField(max_length=50)),
                ('objtypeid', models.IntegerField(blank=True, null=True)),
                ('redshift', models.CharField(blank=True, max_length=20)),
                ('classifier', models.TextField(blank=True)),
                ('spectrum_id', models.BigIntegerField(blank=True, null=True)),
                ('payload', models.JSONField(blank=True, null=True)),
                ('outcome', models.CharField(choices=[('dry_run', 'dry_run'), ('sent', 'sent'), ('rejected', 'rejected'), ('error', 'error')], max_length=10)),
                ('status_code', models.IntegerField(blank=True, null=True)),
                ('response_text', models.TextField(blank=True)),
                ('report_id', models.CharField(blank=True, max_length=50)),
                ('tides', models.ForeignKey(db_column='tides_id', db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='tns_reports', to='custom_code.TidesTarget')),
            ],
            options={'db_table': 'tides_tns_report', 'ordering': ['-created']},
        ),
        migrations.CreateModel(
            name='DutyRota',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('start_date', models.DateField()),
                ('end_date', models.DateField()),
                ('names', models.TextField(help_text='Classifier names as they should appear on TNS, one per line or comma-separated')),
                ('notes', models.TextField(blank=True)),
            ],
            options={'db_table': 'tides_duty_rota', 'ordering': ['-start_date']},
        ),
    ]
