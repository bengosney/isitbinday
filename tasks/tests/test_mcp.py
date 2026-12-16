# Standard Library
from datetime import date, timedelta
from types import SimpleNamespace

# Django
from django.contrib.auth.models import AnonymousUser, User
from django.utils import timezone

# Third Party
import pytest

# Locals
from ..mcp import TaskTools
from ..models import Task


@pytest.fixture
def tools(user):
    return TaskTools(request=SimpleNamespace(user=user))


@pytest.mark.django_db
def test_create_and_get(tools, user):
    created = tools.create_task("Put the bins out", due_date="2026-12-20", repeats="2 weeks", effort=1)
    task = Task.objects.get(pk=created["id"])
    assert task.owner == user
    assert task.due_date == date(2026, 12, 20)
    assert task.repeats == "2 weeks"
    assert tools.get_task(task.pk)["title"] == "Put the bins out"


@pytest.mark.django_db
@pytest.mark.parametrize("repeats", ["every tuesday", "banana", "month"])
def test_create_rejects_repeats_that_would_break_done(tools, repeats):
    with pytest.raises(ValueError):
        tools.create_task("Bins", repeats=repeats)
    assert not Task.objects.exists()


@pytest.mark.django_db
def test_create_rejects_bad_date(tools):
    with pytest.raises(ValueError):
        tools.create_task("Bins", due_date="next friday")


@pytest.mark.django_db
def test_list_matches_the_app(tools, user):
    tools.create_task("Visible")
    tools.create_task("Later", show_after=(timezone.localdate() + timedelta(days=3)).isoformat())
    archived = Task.objects.create(owner=user, title="Old", state=Task.STATE_DONE, archived=Task.ARCHIVE_STATE_ARCHIVED)
    assert [t["title"] for t in tools.list_tasks()] == ["Visible"]
    assert [t["title"] for t in tools.list_tasks(include_upcoming=True)] == ["Visible", "Later"]
    with pytest.raises(ValueError):
        tools.get_task(archived.pk)


@pytest.mark.django_db
def test_list_filters(tools):
    bins = tools.create_task("Bins")
    tools.create_task("Hoover")
    tools.change_task_state(bins["id"], "start")
    assert [t["title"] for t in tools.list_tasks(state="doing")] == ["Bins"]
    assert [t["title"] for t in tools.list_tasks(search="hoo")] == ["Hoover"]


@pytest.mark.django_db
def test_only_my_tasks(tools):
    mine = tools.create_task("Mine")
    other = TaskTools(request=SimpleNamespace(user=User.objects.create_user("other", password="pw")))
    assert other.list_tasks() == []
    for call in (
        lambda: other.get_task(mine["id"]),
        lambda: other.update_task(mine["id"], title="Hijacked"),
        lambda: other.change_task_state(mine["id"], "done"),
        lambda: other.create_task("Sneaky", blocked_by=mine["id"]),
    ):
        with pytest.raises(ValueError):
            call()
    assert Task.objects.get(pk=mine["id"]).title == "Mine"


@pytest.mark.django_db
def test_update(tools):
    blocker = tools.create_task("Buy bags")
    task = tools.create_task("Bins", due_date="2026-12-20", repeats="1 week")
    updated = tools.update_task(task["id"], title="Bins and recycling", due_date="", blocked_by=blocker["id"])
    assert updated["title"] == "Bins and recycling"
    assert updated["due_date"] is None
    assert updated["repeats"] == "1 week"
    assert updated["blocked_by"] == blocker["id"]
    assert tools.update_task(task["id"], blocked_by=0)["blocked_by"] is None
    with pytest.raises(ValueError):
        tools.update_task(task["id"], blocked_by=task["id"])


@pytest.mark.django_db
def test_state_changes(tools):
    task = tools.create_task("Bins")
    assert tools.change_task_state(task["id"], "start")["task"]["state"] == "doing"
    assert tools.change_task_state(task["id"], "back_to_todo")["task"]["state"] == "todo"
    done = tools.change_task_state(task["id"], "done")["task"]
    assert done["state"] == "done"
    assert done["completed"] is not None
    with pytest.raises(ValueError, match="Can't start a task that is done"):
        tools.change_task_state(task["id"], "start")


@pytest.mark.django_db
def test_done_on_repeating_task_returns_next(tools):
    task = tools.create_task("Bins", repeats="2 weeks", effort=2)
    result = tools.change_task_state(task["id"], "done")
    next_task = result["next_task"]
    assert next_task["id"] != task["id"]
    assert next_task["title"] == "Bins"
    assert next_task["state"] == "todo"
    assert next_task["show_after"] == (timezone.localdate() + timedelta(days=14)).isoformat()
    # It's hidden until then, like in the app
    assert next_task["id"] not in [t["id"] for t in tools.list_tasks()]
    assert next_task["id"] in [t["id"] for t in tools.list_tasks(include_upcoming=True)]


@pytest.mark.django_db
def test_anonymous_is_refused():
    with pytest.raises(PermissionError):
        TaskTools(request=SimpleNamespace(user=AnonymousUser())).list_tasks()


@pytest.mark.django_db
def test_show_after_is_a_date_on_create(tools):
    created = tools.create_task("Bins")
    assert created["show_after"] == timezone.localdate().isoformat()
    assert tools.get_task(created["id"])["show_after"] == created["show_after"]


@pytest.mark.django_db
def test_long_title_is_rejected_not_cut(tools):
    with pytest.raises(ValueError):
        tools.create_task("x" * 256)
    task = tools.create_task("Bins")
    with pytest.raises(ValueError):
        tools.update_task(task["id"], title="x" * 256)
    assert tools.get_task(task["id"])["title"] == "Bins"


@pytest.mark.django_db
def test_done_with_stored_bad_repeats_explains(tools, user):
    # Saved before this validation existed, or through the REST API
    task = Task.objects.create(owner=user, title="Bins", repeats="every tuesday")
    with pytest.raises(ValueError, match="update_task"):
        tools.change_task_state(task.pk, "done")
    assert Task.objects.get(pk=task.pk).state == "todo"
    assert Task.objects.count() == 1


@pytest.mark.django_db
def test_update_only_writes_changed_fields(tools):
    task = tools.create_task("Bins")
    stale = Task.objects.get(pk=task["id"])
    tools.change_task_state(task["id"], "start")
    # An update made from an instance loaded before the state change mustn't undo it
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(TaskTools, "_task", lambda self, task_id: stale)
        tools.update_task(task["id"], effort=3)
    fresh = Task.objects.get(pk=task["id"])
    assert fresh.state == "doing"
    assert fresh.effort == 3


@pytest.mark.django_db
def test_next_task_is_the_copy_done_created(tools, user):
    task = tools.create_task("Bins", repeats="1 week")
    result = tools.change_task_state(task["id"], "done")
    copy = Task.objects.get(pk=result["next_task"]["id"])
    assert copy.title == "Bins"
    assert copy.repeats == "1 week"
    assert Task.objects.filter(title="Bins").count() == 2


@pytest.mark.django_db
def test_create_retry_with_request_id_returns_the_same_task(tools):
    first = tools.create_task("Bins", request_id="abc-123")
    again = tools.create_task("Bins", request_id="abc-123")
    assert again["id"] == first["id"]
    assert Task.objects.count() == 1
    assert tools.create_task("Bins", request_id="def-456")["id"] != first["id"]
    assert tools.create_task("Bins")["id"] != first["id"]  # no request_id: always a new task
    assert Task.objects.count() == 3


@pytest.mark.django_db
def test_request_ids_are_per_user(tools):
    tools.create_task("Bins", request_id="abc-123")
    other = TaskTools(request=SimpleNamespace(user=User.objects.create_user("other", password="pw")))
    assert other.create_task("Hoover", request_id="abc-123")["title"] == "Hoover"


@pytest.mark.django_db
def test_create_retry_race_returns_the_winner(tools, user):
    winner = Task.objects.create(owner=user, title="Bins", request_id="abc-123")
    # The lookup missed it (the other request hadn't committed yet), so the insert collides
    with pytest.MonkeyPatch.context() as mp:
        real_filter = Task.objects.for_user(user).filter
        calls = []

        def filter_once_empty(*args, **kwargs):
            calls.append(kwargs)
            qs = real_filter(*args, **kwargs)
            return qs.none() if len(calls) == 1 else qs

        mp.setattr("tasks.mcp.Task.objects.for_user", lambda u: SimpleNamespace(filter=filter_once_empty))
        assert tools.create_task("Bins", request_id="abc-123")["id"] == winner.pk


@pytest.mark.django_db
def test_repeat_copies_do_not_inherit_request_id(tools):
    task = tools.create_task("Bins", repeats="1 week", request_id="abc-123")
    next_task = tools.change_task_state(task["id"], "done")["next_task"]
    assert Task.objects.get(pk=next_task["id"]).request_id == ""


@pytest.mark.django_db
def test_details(tools):
    task = tools.create_task(
        "Look at oxyde", details="https://github.com/mr-fatalyst/oxyde - async ORM, compare with Django"
    )
    tools.create_task("Bins", details="Green bin")
    assert Task.objects.get(pk=task["id"]).details.startswith("https://github.com")
    assert [t["id"] for t in tools.list_tasks(search="async ORM")] == [task["id"]]
    tools.update_task(task["id"], details="")
    assert Task.objects.get(pk=task["id"]).details == ""


@pytest.mark.django_db
def test_details_keeps_argument_order(tools):
    # details was added last, so positional callers of the older signature still line up
    task = tools.create_task("Bins", "2026-12-20")
    assert task["due_date"] == "2026-12-20"
    assert task["details"] == ""


@pytest.mark.django_db
def test_repeat_copy_keeps_details(tools):
    task = tools.create_task("Bins", details="Green bin and black bin", repeats="1 week")
    next_task = tools.change_task_state(task["id"], "done")["next_task"]
    assert Task.objects.get(pk=next_task["id"]).details == "Green bin and black bin"
