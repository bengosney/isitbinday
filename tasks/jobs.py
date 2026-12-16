"""Background jobs for tasks.

Plain functions for now, run by management commands from Dokku cron (app.json). To move one to
Django's tasks framework later, decorate it with ``@django.tasks.task`` and have the command (or
whatever schedules it) call ``.enqueue()`` instead of calling it directly.
"""

# Standard Library
from datetime import date, timedelta

# Django
from django.utils import timezone

# Locals
from .models import Task

DEFAULT_ARCHIVE_AFTER_DAYS = 3


def archive_cutoff(days: int = DEFAULT_ARCHIVE_AFTER_DAYS) -> date:
    """The date on or before which finished tasks get archived."""
    if days < 0:
        raise ValueError("days can't be negative")
    return timezone.localdate() - timedelta(days=days)


def archive_finished_tasks(days: int = DEFAULT_ARCHIVE_AFTER_DAYS, owner=None, before: date | None = None) -> int:
    """Archive done and cancelled tasks finished at least ``days`` days ago; everyone's unless ``owner`` is given.

    Pass ``before`` to use a cutoff worked out already (it wins over ``days``). Returns how many were archived.
    """
    return Task.auto_archive(before or archive_cutoff(days), owner=owner)
