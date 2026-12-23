from django.contrib import admin
from guardian.admin import GuardedModelAdmin
from tom_targets.models import Target
from tom_targets.admin import TargetAdmin as TomTargetAdmin

admin.site.unregister(Target)

@admin.register(Target)
class TargetAdmin(TomTargetAdmin, GuardedModelAdmin):
    pass


from custom_code.models import DutyRota, TnsName, TnsReport


@admin.register(DutyRota)
class DutyRotaAdmin(admin.ModelAdmin):
    list_display = ('start_date', 'end_date', 'names', 'notes')
    date_hierarchy = 'start_date'


@admin.register(TnsReport)
class TnsReportAdmin(admin.ModelAdmin):
    """Read-only log of every report built for TNS."""
    list_display = ('created', 'tns_name', 'tides_id', 'outcome', 'mode', 'objtypeid', 'redshift',
                    'classifier', 'report_id', 'status_code')
    list_filter = ('outcome', 'mode', 'tns_url')
    search_fields = ('tns_name', 'report_id', 'classifier')
    readonly_fields = [f.name for f in TnsReport._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(TnsName)
class TnsNameAdmin(admin.ModelAdmin):
    """TNS names found per target; delete one to force a fresh lookup."""
    list_display = ('tns_name', 'tides_id', 'source', 'tns_url', 'found_at')
    list_filter = ('source', 'tns_url')
    search_fields = ('tns_name',)
    raw_id_fields = ('tides',)
