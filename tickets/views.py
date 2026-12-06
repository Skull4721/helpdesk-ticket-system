from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from kb.models import Article, suggest

from . import services
from .forms import AssignForm, CommentForm, NewTicketForm, ReopenForm, ResolveForm
from .metrics import build_dashboard
from .models import Ticket
from .roles import agent_required, is_agent, manager_required
from .services import TransitionError


def _visible_ticket(request, pk: int) -> Ticket:
    """Requesters only see their own tickets. Others get 404, not 403, so
    ticket numbers can't be probed."""
    ticket = get_object_or_404(Ticket.objects.select_related("requester", "assignee"), pk=pk)
    if not is_agent(request.user) and ticket.requester_id != request.user.pk:
        raise Http404
    return ticket


def _run(request, ticket: Ticket, action, success: str):
    try:
        action()
        messages.success(request, success)
    except TransitionError as err:
        messages.error(request, str(err))
    except PermissionDenied:
        messages.error(request, "You don't have permission to do that.")
    return redirect(ticket)


@login_required
def home(request):
    if is_agent(request.user):
        return redirect("tickets:queue")
    tickets = Ticket.objects.filter(requester=request.user).order_by("-created_at")
    return render(request, "tickets/my_tickets.html", {"tickets": tickets})


@login_required
def new_ticket(request):
    form = NewTicketForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        ticket = services.create_ticket(requester=request.user, **form.cleaned_data)
        messages.success(request, f"Ticket #{ticket.pk} submitted. You'll get updates by email.")
        return redirect(ticket)
    return render(request, "tickets/new_ticket.html", {"form": form})


@login_required
def detail(request, pk: int):
    ticket = _visible_ticket(request, pk)
    agent = is_agent(request.user)
    comments = ticket.comments.select_related("author")
    if not agent:
        comments = comments.filter(internal=False)
    context = {
        "ticket": ticket,
        "comments": comments,
        "events": ticket.events.select_related("actor") if agent else None,
        "response_sla": services.response_sla(ticket),
        "resolution_sla": services.resolution_sla(ticket),
        "comment_form": CommentForm(),
        "resolve_form": ResolveForm(),
        "reopen_form": ReopenForm(),
        "assign_form": AssignForm(initial={"assignee": ticket.assignee_id, "category": ticket.category}),
        "suggestions": suggest(f"{ticket.subject} {ticket.description}", ticket.category) if ticket.is_open else [],
    }
    return render(request, "tickets/detail.html", context)


@login_required
@require_POST
def comment(request, pk: int):
    ticket = _visible_ticket(request, pk)
    form = CommentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Write a reply first.")
        return redirect(ticket)
    return _run(request, ticket, lambda: services.add_comment(
        ticket, author=request.user, body=form.cleaned_data["body"],
        internal=form.cleaned_data["internal"], wait_for_requester=form.cleaned_data["wait_for_requester"],
    ), "Reply added.")


@agent_required
@require_POST
def start(request, pk: int):
    ticket = _visible_ticket(request, pk)
    return _run(request, ticket, lambda: services.start_work(ticket, actor=request.user), "Ticket is in progress.")


@agent_required
@require_POST
def resolve(request, pk: int):
    ticket = _visible_ticket(request, pk)
    form = ResolveForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Describe the fix (at least 10 characters).")
        return redirect(ticket)
    return _run(request, ticket, lambda: services.resolve(ticket, actor=request.user, note=form.cleaned_data["note"]),
                "Ticket resolved.")


@login_required
@require_POST
def reopen(request, pk: int):
    ticket = _visible_ticket(request, pk)
    form = ReopenForm(request.POST)
    reason = form.cleaned_data["reason"] if form.is_valid() else ""
    return _run(request, ticket, lambda: services.reopen(ticket, actor=request.user, reason=reason), "Ticket reopened.")


@login_required
@require_POST
def self_resolve(request, pk: int, article_pk: int):
    ticket = _visible_ticket(request, pk)
    article = get_object_or_404(Article, pk=article_pk, published=True)

    def act():
        services.self_resolve(ticket, actor=request.user, article_title=article.title)
        Article.objects.filter(pk=article.pk).update(helpful_yes=F("helpful_yes") + 1)

    return _run(request, ticket, act, "Glad that fixed it! The ticket is resolved.")


@agent_required
@require_POST
def assign(request, pk: int):
    ticket = _visible_ticket(request, pk)
    form = AssignForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Pick a valid agent and category.")
        return redirect(ticket)

    def act():
        services.recategorize(ticket, actor=request.user, category=form.cleaned_data["category"])
        if form.cleaned_data["assignee"] != ticket.assignee:
            services.assign(ticket, actor=request.user, assignee=form.cleaned_data["assignee"])

    return _run(request, ticket, act, "Ticket updated.")


@agent_required
def queue(request):
    view = request.GET.get("view", "mine")
    qs = Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES).select_related("requester", "assignee")
    if view == "mine":
        qs = qs.filter(assignee=request.user)
    elif view == "unassigned":
        qs = qs.filter(assignee__isnull=True)
    elif view == "escalated":
        qs = qs.filter(Q(escalated=True) | Q(response_breached=True))
    q = request.GET.get("q", "").strip()
    if q:
        match = Q(subject__icontains=q) | Q(description__icontains=q)
        if q.lstrip("#").isdigit():
            match |= Q(pk=int(q.lstrip("#")))
        qs = qs.filter(match)
    tickets = list(qs[:200])
    for t in tickets:
        t.sla = services.resolution_sla(t)
    tickets.sort(key=lambda t: (t.priority, -t.sla.fraction_used))
    return render(request, "tickets/queue.html", {"tickets": tickets, "view": view, "q": q})


@manager_required
def dashboard(request):
    try:
        days = min(max(int(request.GET.get("days", 30)), 1), 365)
    except ValueError:
        days = 30
    return render(request, "tickets/dashboard.html", {"d": build_dashboard(days)})
