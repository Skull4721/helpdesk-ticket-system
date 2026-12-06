from django.contrib import admin

from .models import Article


@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    list_display = ("title", "category", "published", "views", "helpful_yes", "helpful_no", "updated_at")
    list_filter = ("category", "published")
    search_fields = ("title", "keywords", "body")
