from django.contrib.auth.decorators import login_required
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .models import Article, suggest


@login_required
def index(request):
    q = request.GET.get("q", "").strip()
    articles = suggest(q, limit=10) if q else Article.objects.filter(published=True)
    return render(request, "kb/index.html", {"articles": articles, "q": q})


@login_required
def article(request, pk: int):
    a = get_object_or_404(Article, pk=pk, published=True)
    Article.objects.filter(pk=pk).update(views=F("views") + 1)
    voted = pk in request.session.get("kb_voted", [])
    return render(request, "kb/article.html", {"article": a, "voted": voted})


@login_required
@require_POST
def vote(request, pk: int):
    a = get_object_or_404(Article, pk=pk, published=True)
    voted = request.session.get("kb_voted", [])
    if pk not in voted:  # one vote per article per session
        field = "helpful_yes" if request.POST.get("helpful") == "yes" else "helpful_no"
        Article.objects.filter(pk=pk).update(**{field: F(field) + 1})
        request.session["kb_voted"] = [*voted, pk]
    return redirect(a)
