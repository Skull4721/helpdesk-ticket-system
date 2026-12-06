"""One place to read the time, so tests can move it forward."""

from django.utils import timezone


def now():
    return timezone.now()
