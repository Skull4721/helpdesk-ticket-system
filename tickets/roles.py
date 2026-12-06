"""Roles come from Django groups: anyone signed in can be a requester; members
of "Agents" work tickets; members of "Managers" also see metrics and can
reassign. Superusers count as managers."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

AGENTS = "Agents"
MANAGERS = "Managers"


def _in_group(user, name: str) -> bool:
    if not user.is_authenticated:
        return False
    cache = getattr(user, "_group_names", None)
    if cache is None:
        cache = set(user.groups.values_list("name", flat=True))
        user._group_names = cache
    return name in cache


def is_manager(user) -> bool:
    return user.is_authenticated and (user.is_superuser or _in_group(user, MANAGERS))


def is_agent(user) -> bool:
    return is_manager(user) or _in_group(user, AGENTS)


def agent_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_agent(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def manager_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_manager(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper
