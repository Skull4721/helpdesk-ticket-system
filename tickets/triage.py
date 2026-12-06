"""Automatic ticket triage: guess the category and spot signs of wide impact.

Deliberately rule-based instead of machine learning: every decision can be
explained ("matched 'printer', 'toner'"), it needs no training data, and an
agent can fix a wrong rule in one line. Agents can always override the result,
and overrides are recorded so the rules can be tuned from real tickets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# category -> {keyword or phrase: weight}. Phrases are matched as whole words.
RULES: dict[str, dict[str, int]] = {
    "account_access": {
        "password": 3, "locked out": 4, "locked": 2, "login": 3, "log in": 3, "sign in": 3,
        "mfa": 4, "two-factor": 4, "2fa": 4, "authenticator": 3, "reset": 1, "account": 1,
        "access denied": 3, "permission": 2, "permissions": 2,
    },
    "printer": {
        "printer": 4, "print": 3, "printing": 3, "toner": 4, "paper jam": 4, "jam": 2,
        "scanner": 3, "scan": 2, "label printer": 4,
    },
    "network": {
        "wifi": 4, "wi-fi": 4, "internet": 4, "network": 3, "vpn": 4, "ethernet": 3,
        "no connection": 3, "disconnect": 2, "disconnected": 2, "dns": 3, "slow internet": 4,
    },
    "email": {
        "email": 4, "e-mail": 4, "outlook": 4, "inbox": 3, "mailbox": 3, "calendar": 2,
        "spam": 2, "phishing": 4, "attachment": 2,
    },
    "hardware": {
        "laptop": 3, "computer": 2, "monitor": 3, "screen": 2, "keyboard": 3, "mouse": 3,
        "battery": 3, "won't turn on": 4, "wont turn on": 4, "blue screen": 4, "dock": 2,
        "headset": 3, "workstation": 2,
    },
    "software": {
        "install": 3, "installation": 3, "update": 2, "crash": 3, "crashes": 3, "error": 1,
        "application": 2, "app": 1, "license": 3, "excel": 3, "teams": 2, "freezes": 2,
    },
}

CATEGORY_LABELS = {
    "account_access": "Account & access",
    "printer": "Printers & scanners",
    "network": "Network & Wi-Fi",
    "email": "Email & calendar",
    "hardware": "Hardware",
    "software": "Software",
    "general": "General",
}

# Which team should pick up each category.
ASSIGNMENT_GROUPS = {
    "account_access": "Service Desk",
    "printer": "Service Desk",
    "email": "Service Desk",
    "software": "Service Desk",
    "hardware": "Desktop Support",
    "network": "Network Team",
    "general": "Service Desk",
}

# Words suggesting more than one person is affected. Requesters often pick
# "just me" when the whole office is down, so these can raise the impact.
WIDE_IMPACT_PATTERNS = [
    r"\beveryone\b", r"\bwhole (office|building|floor|team|clinic)\b", r"\ball (users|staff|computers)\b",
    r"\bnobody can\b", r"\bno one can\b", r"\bentire (office|building|team)\b", r"\boutage\b",
]
SECURITY_PATTERNS = [r"\bphishing\b", r"\bvirus\b", r"\bmalware\b", r"\bransomware\b", r"\bhacked\b",
                     r"\bsuspicious (email|link|login)\b"]

MIN_CONFIDENCE = 0.5  # below this, the ticket is flagged for a human to categorize


@dataclass(frozen=True)
class TriageResult:
    category: str
    confidence: float
    matched: tuple[str, ...] = field(default_factory=tuple)
    wide_impact: bool = False
    security_concern: bool = False

    @property
    def needs_review(self) -> bool:
        return self.category == "general"

    @property
    def assignment_group(self) -> str:
        return ASSIGNMENT_GROUPS[self.category]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", text) is not None


def classify(subject: str, description: str = "") -> TriageResult:
    # The subject is usually the clearest signal, so it counts double.
    subject_n, body_n = _normalize(subject), _normalize(description)
    scores: dict[str, int] = {}
    matched: dict[str, list[str]] = {}
    for category, keywords in RULES.items():
        for phrase, weight in keywords.items():
            hits = 2 * _contains(subject_n, phrase) + _contains(body_n, phrase)
            if hits:
                scores[category] = scores.get(category, 0) + weight * hits
                matched.setdefault(category, []).append(phrase)

    full = f"{subject_n} {body_n}"
    wide = any(re.search(p, full) for p in WIDE_IMPACT_PATTERNS)
    security = any(re.search(p, full) for p in SECURITY_PATTERNS)

    if not scores:
        return TriageResult("general", 0.0, (), wide, security)

    best = max(scores, key=lambda c: (scores[c], c))
    confidence = round(scores[best] / sum(scores.values()), 2)
    if confidence < MIN_CONFIDENCE:
        return TriageResult("general", confidence, tuple(matched[best]), wide, security)
    return TriageResult(best, confidence, tuple(matched[best]), wide, security)
