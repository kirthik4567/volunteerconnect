from django.contrib import admin

from .models import (Announcement, Attendance, AuditLog, Event, Profile, Shift, Signup, Zone)

for model in (Zone, Profile, Event, Shift, Signup, Attendance, Announcement):
    admin.site.register(model)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "actor", "action", "object_type", "object_id", "old_state", "new_state", "result")
    list_filter = ("action", "result")

    def has_change_permission(self, request, obj=None):
        return False  # audit history is read-only

    def has_delete_permission(self, request, obj=None):
        return False
