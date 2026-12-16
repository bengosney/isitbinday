# Standard Library
import datetime
import json
from io import StringIO
from pathlib import Path

# Django
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db.models.query import QuerySet
from django.utils import timezone

# Third Party
import pytest

# Locals
from ..jobs import archive_finished_tasks
from ..models import Task


def _finished(owner, title, days_ago, state=Task.STATE_DONE):
    return Task.objects.create(
        owner=owner, title=title, state=state, completed=timezone.now() - datetime.timedelta(days=days_ago)
    )


def _archived(task):
    return Task.objects.get(pk=task.pk).archived == Task.ARCHIVE_STATE_ARCHIVED


@pytest.mark.django_db
def test_command_archives_everyones_old_finished_tasks():
    ben, other = User.objects.create_user("ben"), User.objects.create_user("other")
    old_done = _finished(ben, "Old done", 10)
    old_cancelled = _finished(other, "Old cancelled", 10, state=Task.STATE_CANCELED)
    recent = _finished(ben, "Recent", 1)
    open_task = Task.objects.create(owner=ben, title="Still to do")

    out = StringIO()
    call_command("auto_archive", "--days", "3", stdout=out)

    assert "Archived 2 tasks" in out.getvalue()
    assert _archived(old_done) and _archived(old_cancelled)
    assert not _archived(recent) and not _archived(open_task)


@pytest.mark.django_db
def test_command_defaults_to_three_days():
    task = _finished(User.objects.create_user("ben"), "Four days ago", 4)
    call_command("auto_archive", stdout=StringIO())
    assert _archived(task)


@pytest.mark.django_db
def test_job_can_be_limited_to_one_owner():
    ben, other = User.objects.create_user("ben"), User.objects.create_user("other")
    mine, theirs = _finished(ben, "Mine", 10), _finished(other, "Theirs", 10)
    assert archive_finished_tasks(3, owner=ben) == 1
    assert _archived(mine) and not _archived(theirs)


def test_job_rejects_negative_days():
    with pytest.raises(ValueError):
        archive_finished_tasks(-1)


def test_cron_runs_the_command_daily():
    app = json.loads((Path(settings.BASE_DIR) / "app.json").read_text())
    entries = [c for c in app["cron"] if c["command"].startswith("python manage.py auto_archive")]
    assert len(entries) == 1
    assert entries[0]["schedule"] == "17 3 * * *"  # daily at 03:17 UTC


@pytest.mark.django_db
def test_old_done_task_without_completed_is_archived():
    task = Task.objects.create(owner=User.objects.create_user("ben"), title="Done long ago", state=Task.STATE_DONE)
    Task.objects.filter(pk=task.pk).update(last_updated=timezone.now() - datetime.timedelta(days=10))
    assert archive_finished_tasks(3) == 1
    assert _archived(task)


@pytest.mark.django_db
def test_task_finished_recently_by_the_time_it_is_locked_is_skipped(monkeypatch):
    # Picked as a candidate, then marked done again just now, before the job locks it
    task = _finished(User.objects.create_user("ben"), "Old", 10)
    real_values_list = QuerySet.values_list

    def candidates_then_update(self, *args, **kwargs):
        pks = list(real_values_list(self, *args, **kwargs))
        Task.objects.filter(pk=task.pk).update(completed=timezone.now())
        return pks

    monkeypatch.setattr(QuerySet, "values_list", candidates_then_update)
    assert archive_finished_tasks(3) == 0
    monkeypatch.undo()
    assert not _archived(task)
