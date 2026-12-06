from django.contrib import admin

from .models import Comment, Ticket, TicketEvent


class CommentInline(admin.TabularInline):
    model = Comment
    extra = 0
    readonly_fields = ("author", "created_at")


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ("id", "subject", "status", "priority", "category", "assignee", "requester", "created_at")
    list_filter = ("status", "priority", "category", "escalated", "security_concern")
    search_fields = ("subject", "description", "requester__username")
    inlines = [CommentInline]


@admin.register(TicketEvent)
class TicketEventAdmin(admin.ModelAdmin):
    list_display = ("ticket", "kind", "actor", "created_at")
    list_filter = ("kind",)

    # History is append-only, even for admins.
    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
