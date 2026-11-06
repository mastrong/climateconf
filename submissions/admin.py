import secrets

from django.contrib import admin

from .models import EmailLog, Submitter


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    """Read-only audit trail of every email the system tried to send."""
    list_display = ['created_at', 'template_slug', 'recipient', 'status', 'edition']
    list_filter = ['status', 'template_slug', 'edition']
    search_fields = ['recipient', 'subject', 'error']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Submitter)
class SubmitterAdmin(admin.ModelAdmin):
    """Organisers can reset a forgotten PIN. The new PIN is shown once, to pass on to the author."""
    list_display = ['email', 'edition', 'locked_until', 'created_at']
    list_filter = ['edition']
    search_fields = ['email']
    fields = ['edition', 'email', 'locked_until', 'failed_attempts']
    readonly_fields = fields
    actions = ['reset_pin']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.action(description='Reset PIN (shows the new PIN once)')
    def reset_pin(self, request, queryset):
        for submitter in queryset:
            pin = f'{secrets.randbelow(10**6):06d}'
            submitter.set_pin(pin)
            submitter.save()
            self.message_user(request, f'{submitter.email}: new PIN {pin}')
