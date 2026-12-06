"""Demo data: users in each role, help articles, and ~30 days of ticket history
run through the real services (so SLAs, events and metrics are realistic).

  python manage.py seed_demo            # refuses if tickets already exist
  python manage.py seed_demo --reset    # wipe tickets and articles first

Never run this against real data.
"""

from __future__ import annotations

import os
import random
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from kb.models import Article
from tickets import clock, services
from tickets.escalation import run_sla_checks
from tickets.models import Ticket
from tickets.roles import AGENTS, MANAGERS
from tickets.sla import add_business_time

ARTICLES = [
    ("Printer shows 'offline'", "printer", "printer offline print queue spooler",
     "Check the printer is on and the screen shows no error.\n\n"
     "On your PC open Settings > Bluetooth & devices > Printers & scanners and select the printer.\n\n"
     "Click 'Open print queue', then in the menu choose Printer > uncheck 'Use Printer Offline'.\n\n"
     "Still offline? Restart the printer, wait 1 minute, then print a test page."),
    ("Paper jam or 'replace toner' message", "printer", "jam paper toner cartridge",
     "Open the front and back doors and pull jammed paper out slowly in the direction it travels.\n\n"
     "For toner: take the cartridge out, shake it side to side 5 times, and reinstall.\n\n"
     "If the message stays, open a ticket and we'll bring a new cartridge."),
    ("Reset your password or unlock your account", "account_access", "password locked out login reset expired",
     "Go to the password reset page and enter your work email.\n\n"
     "Use the code sent to your phone to choose a new password (12+ characters).\n\n"
     "Locked out after too many tries? Wait 15 minutes; the lock clears on its own."),
    ("Set up the authenticator app (MFA)", "account_access", "mfa two-factor 2fa authenticator new phone",
     "Install the authenticator app on your phone.\n\n"
     "Sign in on a computer, choose 'Set up authenticator', and scan the QR code.\n\n"
     "Got a new phone? Open a ticket so we can reset your MFA."),
    ("Wi-Fi connected but no internet", "network", "wifi internet no connection slow",
     "Turn Wi-Fi off and back on, or toggle airplane mode.\n\n"
     "Forget the network and reconnect with the password from the front desk.\n\n"
     "If coworkers are offline too, open a ticket and choose 'my team' or 'whole organization'."),
    ("Connect to the VPN from home", "network", "vpn remote home connect",
     "Open the VPN client and sign in with your work account.\n\n"
     "Approve the MFA prompt on your phone.\n\n"
     "If it fails, restart your home router and try again."),
    ("Outlook won't send or receive", "email", "outlook email inbox send receive offline",
     "Check the bottom bar of Outlook. If it says 'Working offline', "
     "click Send/Receive > Work Offline to turn it off.\n\n"
     "Close Outlook completely and reopen it.\n\n"
     "Try the web version of your email. If that works, the problem is just this computer."),
    ("How to report a phishing email", "email", "phishing spam suspicious link email",
     "Don't click links or open attachments.\n\n"
     "Use the 'Report phishing' button in Outlook.\n\n"
     "If you already clicked something, open a ticket right away and mark it urgent."),
    ("Laptop won't turn on", "hardware", "laptop won't turn on battery power",
     "Plug in the charger and check the charging light.\n\n"
     "Hold the power button for 15 seconds, release, then press it once.\n\n"
     "Still dark? Open a ticket; we have loaner laptops."),
]

TEMPLATES = [
    ("Printer in front office says offline", "Front desk printer shows offline, nothing prints.", 2, 2),
    ("Locked out of my account", "I typed my password wrong too many times and now I'm locked out.", 3, 1),
    ("Wi-Fi keeps disconnecting in exam room 3", "The tablet keeps dropping the wifi.", 3, 2),
    ("Internet down for the whole office", "Nobody can get online, everyone is affected.", 3, 1),
    ("Outlook not receiving email", "No new email since this morning in Outlook.", 3, 2),
    ("Need Excel installed", "New hire needs Excel and Teams installed on her laptop.", 3, 3),
    ("Suspicious email asking for my password", "Got an email that looks like phishing, I clicked the link.", 3, 2),
    ("Monitor flickering", "Second monitor flickers and goes black every few minutes.", 3, 3),
    ("VPN won't connect from home", "VPN error 809 when I try to connect.", 3, 2),
    ("Label printer jammed", "The label printer has a paper jam and lab needs labels.", 2, 1),
    ("New phone, need MFA reset", "Got a new phone and my authenticator codes don't work.", 3, 1),
    ("X-ray workstation won't turn on", "The x-ray workstation won't turn on after the power blip.", 2, 1),
    ("Calendar invites not showing", "Meeting invites aren't showing up in my calendar.", 3, 3),
    ("App crashes when saving", "The scheduling application crashes when I save an appointment. Error 0x80.", 2, 2),
    ("Need access to shared drive", "I need permissions to the billing shared folder.", 3, 3),
]

DEMO_PASSWORD_ENV = "SEED_PASSWORD"  # noqa: S105 - the env var name, not a password


class Command(BaseCommand):
    help = "Create demo users, help articles and a month of ticket history."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="delete existing tickets and articles first")
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, reset: bool, days: int, seed: int, **options):
        if Ticket.objects.exists() and not reset:
            raise CommandError("Tickets already exist. Use --reset to wipe them (demo databases only).")
        password = os.environ.get(DEMO_PASSWORD_ENV, "demo-password-123")
        rng = random.Random(seed)
        with transaction.atomic():
            if reset:
                Ticket.objects.all().delete()
                Article.objects.all().delete()
            users = self._users(password)
            for title, cat, kw, body in ARTICLES:
                Article.objects.create(title=title, category=cat, keywords=kw, body=body,
                                       helpful_yes=rng.randint(3, 40), helpful_no=rng.randint(0, 5))
            self._history(users, rng, days)
        report = run_sla_checks()
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {Ticket.objects.count()} tickets and {Article.objects.count()} articles. {report.summary()}"))
        self.stdout.write(f"Logins (password '{password}'): manager, agent1, agent2, alice, bob, carmen")

    def _users(self, password: str) -> dict:
        User = get_user_model()
        agents, _ = Group.objects.get_or_create(name=AGENTS)
        managers, _ = Group.objects.get_or_create(name=MANAGERS)
        spec = [
            ("manager", "Morgan", "Lee", [managers, agents]),
            ("agent1", "Sam", "Ortiz", [agents]),
            ("agent2", "Riley", "Chen", [agents]),
            ("alice", "Alice", "Nguyen", []),
            ("bob", "Bob", "Hansen", []),
            ("carmen", "Carmen", "Diaz", []),
        ]
        users = {}
        for username, first, last, groups in spec:
            user, created = User.objects.get_or_create(
                username=username, defaults={"first_name": first, "last_name": last,
                                             "email": f"{username}@example.com"})
            if created:
                user.set_password(password)
                user.save()
            user.groups.set(groups)
            users[username] = user
        return users

    def _history(self, users: dict, rng: random.Random, days: int) -> None:
        requesters = [users["alice"], users["bob"], users["carmen"]]
        agents = [users["agent1"], users["agent2"]]
        cal = services.calendar()
        real_now = timezone.now()
        start = real_now - timedelta(days=days)
        t = start
        while t < real_now - timedelta(hours=2):
            t += timedelta(hours=rng.uniform(1, 6))
            # People open tickets while they're at work: move off-hours times
            # into the next business window (P1 outages excepted below).
            t = add_business_time(t, timedelta(minutes=rng.uniform(0, 30)), cal)
            if t >= real_now:
                break
            subject, desc, impact, urgency = rng.choice(TEMPLATES)
            with mock.patch.object(clock, "now", return_value=t):
                ticket = services.create_ticket(requester=rng.choice(requesters), subject=subject,
                                                description=desc, impact=impact, urgency=urgency)
            agent = rng.choice(agents)
            when = add_business_time(t, timedelta(minutes=rng.uniform(5, 90)), cal)
            if when >= real_now:
                continue
            with mock.patch.object(clock, "now", return_value=when):
                services.start_work(ticket, actor=agent)
                services.add_comment(ticket, author=agent, body="Looking into this now.")
            if t > real_now - timedelta(days=2) and rng.random() < 0.6:
                continue  # recent tickets are still being worked
            done = add_business_time(when, timedelta(hours=min(rng.lognormvariate(1.0, 0.9), 30)), cal)
            if done >= real_now:
                continue
            with mock.patch.object(clock, "now", return_value=done):
                if rng.random() < 0.12:
                    article = Article.objects.filter(category=ticket.category).first()
                    if article:
                        services.self_resolve(ticket, actor=ticket.requester, article_title=article.title)
                        continue
                services.resolve(ticket, actor=agent, note="Fixed the issue and confirmed with the requester.")
