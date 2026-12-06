from __future__ import annotations

import re

from django.db import models
from django.urls import reverse

from tickets.triage import CATEGORY_LABELS

STOPWORDS = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "for", "my", "is", "it", "i", "can't", "cant",
    "not", "with", "how", "do", "does", "won't", "wont", "me", "this", "that", "be", "at", "from", "help",
}


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9'-]+", text.lower()) if w not in STOPWORDS}


class Article(models.Model):
    title = models.CharField(max_length=150)
    category = models.CharField(max_length=20, choices=list(CATEGORY_LABELS.items()))
    keywords = models.CharField(max_length=300, blank=True, help_text="Extra search words, separated by spaces")
    body = models.TextField(help_text="Step-by-step fix. Plain text; blank lines separate steps.")
    published = models.BooleanField(default=True)
    views = models.PositiveIntegerField(default=0)
    helpful_yes = models.PositiveIntegerField(default=0)
    helpful_no = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title

    def get_absolute_url(self) -> str:
        return reverse("kb:article", args=[self.pk])

    @property
    def steps(self) -> list[str]:
        return [s.strip() for s in self.body.split("\n\n") if s.strip()]

    def score(self, words: set[str], category: str | None = None) -> float:
        title_words = tokens(self.title)
        extra = tokens(self.keywords)
        body_words = tokens(self.body)
        s = 3 * len(words & title_words) + 2 * len(words & extra) + 0.5 * len(words & body_words)
        if s and category and category == self.category:
            s += 2
        return s


def suggest(text: str, category: str | None = None, limit: int = 3) -> list[Article]:
    """Best-matching published articles for a ticket or a search."""
    words = tokens(text)
    if not words:
        return []
    scored = []
    for article in Article.objects.filter(published=True):
        s = article.score(words, category)
        # An article from a different category must match much more strongly:
        # one shared word like "offline" shouldn't put an Outlook fix on a printer ticket.
        off_topic = category not in (None, "general") and article.category != category
        if s >= (8 if off_topic else 3):
            scored.append((s, article))
    scored.sort(key=lambda sa: (-sa[0], -(sa[1].helpful_yes - sa[1].helpful_no), sa[1].title))
    return [a for _, a in scored[:limit]]
