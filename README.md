# Help Desk Ticket System

[![CI](https://github.com/Skull4721/helpdesk-ticket-system/actions/workflows/ci.yml/badge.svg)](https://github.com/Skull4721/helpdesk-ticket-system/actions/workflows/ci.yml)

An IT help desk where people report tech problems and a service desk team works them, built around how real service desks run: **ITIL priority, business-hours SLAs, automatic triage, escalation, and a self-service knowledge base.**

It's based on the on-site IT support I did at a veterinary emergency hospital: printers going offline, locked accounts, Wi-Fi drops, and X-ray workstations that wouldn't start.

| Requester: submit a problem, get an instant fix suggestion | Agent: work the ticket with internal notes and full history |
|---|---|
| ![Requester view](docs/requester-ticket.png) | ![Agent view](docs/agent-ticket.png) |

| Agent queue, sorted by priority and SLA | Manager dashboard |
|---|---|
| ![Queue](docs/agent-queue.png) | ![Dashboard](docs/manager-dashboard.png) |

## What it does

- **Automatic triage.** Every new ticket is sorted into a category (printers, accounts, network, email, hardware, software) and routed to a team. It's rule-based on purpose: every decision is explainable ("matched *printer*, *offline*"). Unclear tickets go to a human. Agents can override the category, and overrides are recorded so the rules can be tuned.
- **ITIL priority.** Requesters answer two plain questions, *who is affected* and *how much it stops their work*. The standard impact × urgency matrix turns those into P1–P4. If the text says "everyone" or "whole office", impact is raised automatically. Anything that sounds like phishing or malware is never low priority.
- **SLAs in business hours.** Each priority has a first-response and a resolution target. Clocks run 8–5 on workdays and skip weekends and holidays. They handle daylight-saving changes correctly, and P1 outages run 24/7.
- **Pause while waiting on the user.** "Ask requester and pause the SLA clock" stops the timer, and the requester's reply restarts it. Reopened tickets continue where they left off.
- **Escalation job.** `python manage.py check_slas` (run every few minutes by cron or Task Scheduler):
  - flags tickets with no first response in time
  - warns the assignee at 75% of the resolution time
  - escalates breaches to managers
  - auto-closes resolved tickets after 3 days

  It's safe to run repeatedly and never sends the same alert twice.
- **Self-service knowledge base.** Matching help articles show up on the requester's ticket, and "This fixed it" resolves the ticket and counts as self-service. Articles from other categories need a much stronger match, so an Outlook fix never shows up on a printer ticket.
- **Three roles.** Requesters see only their own tickets (others return 404, so ticket numbers can't be probed). Agents work the queue and see internal notes. Managers also get the dashboard.
- **Audit history.** Every change is recorded as an event (who, what, when), and admins can't edit or delete history.
- **Manager dashboard.** On-time rates for response and resolution, median business hours to resolve, self-service rate, reopens, at-risk and overdue tickets, workload per agent, and how often agents correct the auto-triage.

## Architecture

```mermaid
flowchart LR
    R[Requester] -->|submit| V[Django views]
    A[Agent / Manager] --> V
    V --> S["services.py<br/>one transaction per action:<br/>validate → change → history event → notify"]
    S --> T["triage.py<br/>category + impact signals"]
    S --> P["priority.py<br/>impact × urgency → P1–P4"]
    S --> SLA["sla.py<br/>business-hours clock math"]
    S --> DB[(PostgreSQL / SQLite)]
    CRON[cron: check_slas] --> E[escalation.py] --> S
    E -->|email| M[Managers / assignee]
```

| Layer | Files | Notes |
|---|---|---|
| Business rules | `tickets/triage.py`, `priority.py`, `sla.py` | Pure Python, no database. That's where the tricky edge cases live, so they're tested in isolation |
| Use cases | `tickets/services.py`, `escalation.py` | Each action is one transaction with row locks (`SELECT … FOR UPDATE`), so two agents clicking at once can't both apply a change |
| Web | `tickets/views.py`, templates | Thin views. All permission checks happen on the server, and every action requires POST + CSRF |
| Knowledge base | `kb/` | Articles, search, suggestions, helpful votes (one per session) |

**Stack:** Python 3.12 · Django 5.2 LTS · PostgreSQL (SQLite for local dev) · server-rendered HTML/CSS (no JavaScript needed) · pytest · GitHub Actions

## Run it locally

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (Mac/Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py seed_demo      # demo users, help articles, a month of ticket history
python manage.py runserver
```

Open http://127.0.0.1:8000 and sign in with password `demo-password-123` as:

| User | Role |
|---|---|
| `alice`, `bob`, `carmen` | Requesters |
| `agent1`, `agent2` | Agents |
| `manager` | Manager (also has `/admin/`) |

The demo password only exists in your local database. Set `SEED_PASSWORD` to change it.

**Try this:** as `alice`, report "Front desk printer says offline" → see the suggested fix → as `agent1`, add an internal note and ask Alice a question (the SLA pauses) → as `alice`, reply (it resumes) → as `agent1`, resolve → as `manager`, open the dashboard.

## Tests

```bash
pytest --cov
```

64 tests with 95% coverage. They cover:
- triage rules
- the priority matrix
- business-hours math (weekends, holidays, daylight saving)
- the full ticket lifecycle
- pausing and reopening
- the escalation job, including no duplicate alerts
- role permissions through real HTTP requests

CI runs them against **PostgreSQL**, plus `ruff`, a missing-migration check, and Django's production security checklist (`check --deploy`).

Running against PostgreSQL found a real bug that SQLite hid. SQLite ignores row locks, so it never complained, but PostgreSQL refuses to lock the optional side of a join. The SLA job was doing exactly that, and it now locks only the ticket row.

## Production settings

Copy `.env.example`. With `DJANGO_DEBUG=0`, the app refuses to start without a `DJANGO_SECRET_KEY` and turns on secure cookies, HTTPS redirect and HSTS. Static files are served by WhiteNoise, and `gunicorn config.wsgi` runs it.

## Project layout

```text
tickets/             Ticket models, triage, priority, SLA clock, escalation job and views
kb/                  Knowledge base articles and self-service suggestions
config/              Django settings and URLs
templates/, static/  HTML templates and CSS
docs/                Screenshots
tests/               pytest suite (rules, workflow, web)
```

## What CI checks

Every push and pull request runs [GitHub Actions](.github/workflows/ci.yml):

- **Lint + tests (PostgreSQL)**: Ruff lint; No model changes without a migration; Django deployment checklist; Tests with coverage gate; Demo data and SLA job run cleanly

## Ideas for later

- Email-to-ticket (open a ticket by emailing the help desk)
- Train a text classifier on the recorded triage overrides
- Asset inventory: link tickets to the computer or printer involved
- A REST API for integrations

## License

MIT. See [LICENSE](LICENSE).
