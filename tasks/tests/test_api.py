# Standard Library
import datetime

# Django
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

# Third Party
import pytest
from rest_framework import status
from rest_framework.test import APIClient

# Locals
from ..models import Task


@pytest.mark.django_db
def test_requires_auth():
    url = reverse("task-list")
    api_client = APIClient()
    response = api_client.get(url, format="json")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_create_task(api_client):
    url = reverse("task-list")
    default_data = {
        "title": "test task",
    }

    response = api_client.post(url, default_data, format="json")
    assert response.status_code == status.HTTP_201_CREATED
    assert Task.objects.count() == 1


@pytest.mark.django_db
def test_list(api_client, create_tasks):
    url = reverse("task-list")
    count = 5
    create_tasks(count)

    response = api_client.get(url, format="json")
    assert response.status_code == status.HTTP_200_OK
    assert Task.objects.count() == int(response.json()["count"])


@pytest.mark.django_db
def test_list_only_mine(create_tasks, create_insecure_password):
    second_client = APIClient()
    password = create_insecure_password()
    second_user = User.objects.create_user(username="keith", password=password)
    second_client.login(username=second_user.username, password=password)

    create_tasks(5)

    url = reverse("task-list")
    response = second_client.get(url, format="json")
    assert response.status_code == status.HTTP_200_OK
    assert int(response.json()["count"]) == 0


@pytest.mark.django_db
def test_disallowed_transition_is_a_400(api_client):
    task = api_client.post(reverse("task-list"), {"title": "Bins"}, format="json").json()
    assert api_client.get(reverse("task-done", args=[task["id"]])).status_code == 200
    response = api_client.get(reverse("task-do", args=[task["id"]]))
    assert response.status_code == 400
    assert response.json()["status"] is False


@pytest.mark.django_db
def test_unschedulable_repeats_rejected(api_client):
    response = api_client.post(reverse("task-list"), {"title": "Bins", "repeats": "every tuesday"}, format="json")
    assert response.status_code == 400
    assert "repeats" in response.json()
    assert (
        api_client.post(reverse("task-list"), {"title": "Bins", "repeats": "2 weeks"}, format="json").status_code == 201
    )


@pytest.mark.django_db
def test_done_on_repeating_task_via_api_schedules_one_copy(api_client):
    task = api_client.post(reverse("task-list"), {"title": "Bins", "repeats": "1 week"}, format="json").json()
    assert api_client.get(reverse("task-done", args=[task["id"]])).status_code == 200
    assert Task.objects.filter(title="Bins").count() == 2


@pytest.mark.django_db
def test_archived_list_only_has_archived_tasks(api_client, user):
    Task.objects.create(owner=user, title="Active")
    Task.objects.create(owner=user, title="Done, not archived", state=Task.STATE_DONE)
    Task.objects.create(owner=user, title="Archived", state=Task.STATE_DONE, archived=Task.ARCHIVE_STATE_ARCHIVED)
    other = User.objects.create_user("other", password="pw")
    Task.objects.create(owner=other, title="Not mine", state=Task.STATE_DONE, archived=Task.ARCHIVE_STATE_ARCHIVED)

    response = api_client.get(reverse("archived-tasks-list"))
    assert response.status_code == 200
    assert [t["title"] for t in response.json()["results"]] == ["Archived"]


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "post"])
def test_auto_archive_only_touches_my_tasks(api_client, user, method):
    long_ago = timezone.now() - datetime.timedelta(days=10)
    mine = Task.objects.create(owner=user, title="Mine", state=Task.STATE_DONE, completed=long_ago)
    other = User.objects.create_user("other", password="pw")
    theirs = Task.objects.create(owner=other, title="Theirs", state=Task.STATE_DONE, completed=long_ago)

    response = getattr(api_client, method)(reverse("task-auto-archive"))
    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert Task.objects.get(pk=mine.pk).archived == Task.ARCHIVE_STATE_ARCHIVED
    assert Task.objects.get(pk=theirs.pk).archived == Task.ARCHIVE_STATE_ACTIVE


@pytest.mark.django_db
def test_cancelled_tasks_get_auto_archived(user):
    task = Task.objects.create(owner=user, title="Nope")
    task.cancel()
    task.save()
    assert Task.objects.get(pk=task.pk).completed is not None

    Task.auto_archive(timezone.localdate() + datetime.timedelta(days=1), owner=user)
    assert Task.objects.get(pk=task.pk).archived == Task.ARCHIVE_STATE_ARCHIVED


@pytest.mark.django_db
def test_old_cancelled_tasks_without_completed_get_auto_archived(user):
    # Cancelled before cancel() set completed
    task = Task.objects.create(owner=user, title="Old", state=Task.STATE_CANCELED)
    Task.objects.filter(pk=task.pk).update(last_updated=timezone.now() - datetime.timedelta(days=10))

    Task.auto_archive(timezone.localdate() - datetime.timedelta(days=3), owner=user)
    assert Task.objects.get(pk=task.pk).archived == Task.ARCHIVE_STATE_ARCHIVED


@pytest.mark.django_db
def test_auto_archive_includes_the_cutoff_day(user):
    cutoff = timezone.localdate() - datetime.timedelta(days=3)
    late_on_cutoff_day = timezone.make_aware(datetime.datetime.combine(cutoff, datetime.time(18, 0)))
    task = Task.objects.create(owner=user, title="Bins", state=Task.STATE_DONE, completed=late_on_cutoff_day)
    assert Task.auto_archive(cutoff, owner=user) == 1
    assert Task.objects.get(pk=task.pk).archived == Task.ARCHIVE_STATE_ARCHIVED


@pytest.mark.django_db
def test_auto_archive_counts_only_what_it_archived(user):
    long_ago = timezone.now() - datetime.timedelta(days=10)
    Task.objects.create(owner=user, title="Done", state=Task.STATE_DONE, completed=long_ago)
    assert Task.auto_archive(timezone.localdate(), owner=user) == 1
    assert Task.auto_archive(timezone.localdate(), owner=user) == 0


@pytest.mark.django_db
def test_auto_archive_keeps_other_fields(user, monkeypatch):
    # An edit made after auto-archive picked the task mustn't be overwritten
    long_ago = timezone.now() - datetime.timedelta(days=10)
    task = Task.objects.create(owner=user, title="Old title", state=Task.STATE_DONE, completed=long_ago)
    Task.objects.filter(pk=task.pk).update(title="New title")
    Task.auto_archive(timezone.localdate(), owner=user)
    fresh = Task.objects.get(pk=task.pk)
    assert fresh.archived == Task.ARCHIVE_STATE_ARCHIVED
    assert fresh.title == "New title"


@pytest.mark.django_db
@pytest.mark.parametrize("days", ["soon", "-1"])
def test_auto_archive_bad_days_is_a_400(api_client, days):
    assert api_client.post(reverse("task-auto-archive"), {"days": days}, format="json").status_code == 400


@pytest.mark.django_db
def test_task_details_via_api(api_client):
    response = api_client.post(reverse("task-list"), {"title": "Bins", "details": "Green and black"}, format="json")
    assert response.status_code == 201
    task = response.json()
    assert task["details"] == "Green and black"
    assert api_client.post(reverse("task-list"), {"title": "No details"}, format="json").json()["details"] == ""


@pytest.mark.django_db
def test_upcoming_lists_tasks_hidden_until_later(api_client, user):
    today = timezone.localdate()
    Task.objects.create(owner=user, title="Today", show_after=today)
    Task.objects.create(owner=user, title="Next week", show_after=today + datetime.timedelta(days=7))
    Task.objects.create(owner=user, title="Tomorrow", show_after=today + datetime.timedelta(days=1))
    Task.objects.create(
        owner=user,
        title="Archived later",
        show_after=today + datetime.timedelta(days=2),
        state=Task.STATE_DONE,
        archived=Task.ARCHIVE_STATE_ARCHIVED,
    )
    other = User.objects.create_user("other", password="pw")
    Task.objects.create(owner=other, title="Not mine", show_after=today + datetime.timedelta(days=1))

    response = api_client.get(reverse("task-upcoming"))
    assert response.status_code == 200
    results = response.json()["results"]
    assert [t["title"] for t in results] == ["Tomorrow", "Next week"]
    assert results[0]["show_after"] == (today + datetime.timedelta(days=1)).isoformat()
    # ...and the main list still leaves them out
    assert [t["title"] for t in api_client.get(reverse("task-list")).json()["results"]] == ["Today"]


@pytest.mark.django_db
def test_repeat_copy_shows_up_in_upcoming(api_client):
    task = api_client.post(reverse("task-list"), {"title": "Bins", "repeats": "2 weeks"}, format="json").json()
    api_client.get(reverse("task-done", args=[task["id"]]))
    upcoming = api_client.get(reverse("task-upcoming")).json()["results"]
    assert [t["title"] for t in upcoming] == ["Bins"]
    assert upcoming[0]["id"] != task["id"]


@pytest.mark.django_db
def test_show_after_can_be_set(api_client):
    later = (timezone.localdate() + datetime.timedelta(days=3)).isoformat()
    task = api_client.post(reverse("task-list"), {"title": "Later", "show_after": later}, format="json").json()
    assert task["show_after"] == later


@pytest.mark.django_db
def test_upcoming_task_can_be_fetched_and_edited(api_client, user):
    later = Task.objects.create(owner=user, title="Later", show_after=timezone.localdate() + datetime.timedelta(days=5))
    detail = reverse("task-detail", args=[later.pk])
    assert api_client.get(detail).status_code == 200
    assert api_client.patch(detail, {"title": "Later still"}, format="json").status_code == 200
    assert api_client.get(reverse("task-do", args=[later.pk])).status_code == 200
    assert [t["title"] for t in api_client.get(reverse("task-list")).json()["results"]] == []
