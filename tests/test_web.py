"""HTTP-level tests: who can see and do what, through the real views."""

import pytest
from django.urls import reverse

from kb.models import Article, suggest
from tickets.metrics import build_dashboard
from tickets.models import Ticket

pytestmark = pytest.mark.django_db


@pytest.fixture
def article():
    return Article.objects.create(
        title="Printer shows offline", category="printer", keywords="printer offline queue",
        body="Open the print queue.\n\nUncheck 'Use printer offline'.")


def login(client, user):
    client.force_login(user)
    return client


def test_login_required_everywhere(client):
    for name in ["tickets:home", "tickets:new", "tickets:queue", "tickets:dashboard", "kb:index"]:
        resp = client.get(reverse(name))
        assert resp.status_code == 302 and "/login/" in resp["Location"]


def test_health_endpoint(client):
    assert client.get("/health/").json() == {"status": "ok"}


def test_requester_submits_ticket_and_sees_suggestion(client, requester, article, fake_clock):
    login(client, requester)
    resp = client.post(reverse("tickets:new"), {
        "subject": "Printer offline", "description": "Front desk printer says offline",
        "impact": 3, "urgency": 2}, follow=True)
    assert resp.status_code == 200
    t = Ticket.objects.get()
    assert t.requester == requester
    assert b"These might fix it right now" in resp.content
    assert article.title.encode() in resp.content


def test_new_ticket_validation(client, requester):
    login(client, requester)
    resp = client.post(reverse("tickets:new"), {"subject": "hi", "description": "", "impact": 9, "urgency": 1})
    assert resp.status_code == 200 and Ticket.objects.count() == 0


def test_requesters_cannot_see_other_peoples_tickets(client, ticket, other_requester):
    login(client, other_requester)
    assert client.get(ticket.get_absolute_url()).status_code == 404
    assert client.post(reverse("tickets:comment", args=[ticket.pk]), {"body": "hi"}).status_code == 404


def test_internal_notes_hidden_from_requester(client, ticket, agent, requester):
    login(client, agent).post(reverse("tickets:comment", args=[ticket.pk]),
                              {"body": "Requester's printer is model X, known issue", "internal": "on"})
    client.logout()
    page = login(client, requester).get(ticket.get_absolute_url()).content
    assert b"known issue" not in page
    assert b"History" not in page  # audit trail is agent-only


def test_agent_only_pages_and_actions(client, ticket, requester):
    login(client, requester)
    assert client.get(reverse("tickets:queue")).status_code == 403
    assert client.get(reverse("tickets:dashboard")).status_code == 403
    assert client.post(reverse("tickets:start", args=[ticket.pk])).status_code == 403
    assert client.post(reverse("tickets:resolve", args=[ticket.pk]), {"note": "fixed it fixed it"}).status_code == 403
    ticket.refresh_from_db()
    assert ticket.status == "new"


def test_actions_require_post(client, ticket, agent):
    login(client, agent)
    assert client.get(reverse("tickets:start", args=[ticket.pk])).status_code == 405


def test_agent_works_ticket_through_ui(client, ticket, agent):
    login(client, agent)
    queue = client.get(reverse("tickets:queue") + "?view=all")
    assert b"Printer offline" in queue.content
    client.post(reverse("tickets:start", args=[ticket.pk]))
    client.post(reverse("tickets:assign", args=[ticket.pk]), {"assignee": agent.pk, "category": "hardware"})
    resp = client.post(reverse("tickets:resolve", args=[ticket.pk]),
                       {"note": "Replaced the network cable."}, follow=True)
    ticket.refresh_from_db()
    assert ticket.status == "resolved" and ticket.category == "hardware"
    assert b"Ticket resolved." in resp.content


def test_errors_are_shown_not_raised(client, ticket, agent):
    login(client, agent)
    resp = client.post(reverse("tickets:resolve", args=[ticket.pk]), {"note": "short"}, follow=True)
    assert b"at least 10 characters" in resp.content


def test_queue_search_by_number(client, ticket, agent):
    login(client, agent)
    resp = client.get(reverse("tickets:queue"), {"view": "all", "q": f"#{ticket.pk}"})
    assert b"Printer offline" in resp.content


def test_self_resolve_through_article(client, ticket, requester, article):
    login(client, requester)
    client.post(reverse("tickets:self_resolve", args=[ticket.pk, article.pk]))
    ticket.refresh_from_db()
    article.refresh_from_db()
    assert ticket.self_resolved and article.helpful_yes == 1


def test_requester_reopens(client, ticket, agent, requester):
    from tickets import services

    services.start_work(ticket, actor=agent)
    services.resolve(ticket, actor=agent, note="Restarted the print spooler.")
    login(client, requester).post(reverse("tickets:reopen", args=[ticket.pk]), {"reason": "Offline again"})
    ticket.refresh_from_db()
    assert ticket.status == "in_progress"


def test_manager_dashboard(client, ticket, manager, agent, fake_clock):
    from tickets import services

    services.start_work(ticket, actor=agent)
    services.resolve(ticket, actor=agent, note="Restarted the print spooler.")
    resp = login(client, manager).get(reverse("tickets:dashboard"), {"days": "abc"})
    assert resp.status_code == 200 and b"Service desk dashboard" in resp.content
    d = build_dashboard(30)
    assert d.created == 1 and d.resolved == 1 and d.resolution_met_pct == 100.0


def test_kb_search_and_vote_once(client, requester, article):
    login(client, requester)
    assert article.title.encode() in client.get(reverse("kb:index"), {"q": "printer offline"}).content
    assert client.get(reverse("kb:article", args=[article.pk])).status_code == 200
    client.post(reverse("kb:vote", args=[article.pk]), {"helpful": "yes"})
    client.post(reverse("kb:vote", args=[article.pk]), {"helpful": "yes"})
    article.refresh_from_db()
    assert article.helpful_yes == 1 and article.views == 1


def test_suggestions_stay_on_topic(article):
    Article.objects.create(title="Outlook won't send or receive", category="email",
                           keywords="outlook email offline", body="Turn off Working offline.")
    assert suggest("Front desk printer says offline", "printer") == [article]


def test_suggest_ranking(article):
    Article.objects.create(title="Reset your password", category="account_access",
                           keywords="password locked", body="Use the reset page.")
    assert suggest("my printer is offline", "printer") == [article]
    assert suggest("") == []
    assert suggest("the a of") == []


def test_seed_demo_command_runs(fake_clock):
    from django.core.management import call_command

    call_command("seed_demo", "--days", "5")
    assert Ticket.objects.count() > 0 and Article.objects.count() == 9
