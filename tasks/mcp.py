# Standard Library
from datetime import date, datetime
from typing import Literal

# Django
from django.db.models import Q
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

# Third Party
from mcp_server import MCPToolset

# Locals
from .models import Task, TransitionError, validate_repeats

TaskAction = Literal["start", "done", "cancel", "back_to_todo"]

# Tool action name -> Task transition method
ACTIONS = {
    "start": "do",
    "done": "done",
    "cancel": "cancel",
    "back_to_todo": "todo",
}


def _task_data(task: Task) -> dict:
    return {
        "id": task.pk,
        "title": task.title,
        "details": task.details,
        "state": task.state,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "show_after": _as_date(task.show_after),
        "effort": task.effort,
        "repeats": task.repeats,
        "blocked_by": task.blocked_by_id,
        "completed": task.completed.isoformat() if task.completed else None,
    }


def _parse_date(value: str, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"{field} must be a date like 2026-12-31, not {value!r}") from e


def _clean_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise ValueError("A task needs a title")
    if len(title) > 255:
        raise ValueError("Task titles can be at most 255 characters")
    return title


def _as_date(value):
    """show_after defaults to a datetime (timezone.now) until the row is reloaded."""
    if isinstance(value, datetime):
        value = timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    return value.isoformat() if value else None


def _check_repeats(repeats: str) -> None:
    try:
        validate_repeats(repeats)
    except ValidationError as e:
        raise ValueError(e.messages[0]) from None


class TaskTools(MCPToolset):
    """MCP tools for the signed-in user's to-do list."""

    def _user(self):
        user = getattr(self.request, "user", None)
        if user is None or not user.is_authenticated:
            raise PermissionError("Not authenticated")
        return user

    def _tasks(self):
        return Task.objects.for_user(self._user()).exclude(archived=Task.ARCHIVE_STATE_ARCHIVED)

    def _task(self, task_id: int) -> Task:
        task = self._tasks().filter(pk=task_id).first()
        if task is None:
            raise ValueError(f"No task with id {task_id}")
        return task

    def _blocker(self, blocked_by: int | None, task: Task | None = None) -> Task | None:
        if not blocked_by:
            return None
        if task is not None and blocked_by == task.pk:
            raise ValueError("A task can't block itself")
        return self._task(blocked_by)

    def list_tasks(
        self,
        state: Literal["", "todo", "doing", "done", "canceled"] = "",
        search: str = "",
        include_upcoming: bool = False,
        limit: int = 50,
    ) -> list[dict]:
        """List my tasks in my list order.

        By default this is what the app shows: tasks not archived and already due to show
        (show_after is today or earlier). Set include_upcoming to also see repeating tasks
        that are scheduled to come back later. Filter by state and/or text in the title or details.
        """
        qs = self._tasks()
        if not include_upcoming:
            qs = qs.filter(show_after__lte=timezone.localdate())
        if state:
            qs = qs.filter(state=state)
        if search:
            qs = qs.filter(Q(title__icontains=search) | Q(details__icontains=search))
        return [_task_data(t) for t in qs.order_by("position", "pk")[: max(1, min(limit, 200))]]

    def get_task(self, task_id: int) -> dict:
        """Get one of my tasks by id."""
        return _task_data(self._task(task_id))

    def create_task(
        self,
        title: str,
        due_date: str = "",
        repeats: str = "",
        effort: int = 0,
        show_after: str = "",
        blocked_by: int = 0,
        request_id: str = "",
        details: str = "",
    ) -> dict:
        """Add a task to my list.

        details is optional longer notes, e.g. a link and why it's worth a look.
        due_date and show_after are dates like 2026-12-31; show_after hides the task until then.
        repeats is the gap after completing it before it comes back, like "3 days", "2 weeks" or
        "1 month". It's counted from when the task is done, not from a fixed schedule.
        blocked_by is the id of another of my tasks that has to be done first.
        request_id: make up a unique value (e.g. a UUID) for each new task. If you retry the same
        create with the same request_id, you get the task that was already made instead of a duplicate.
        """
        user = self._user()
        request_id = request_id.strip()
        if len(request_id) > 64:
            raise ValueError("request_id can be at most 64 characters")
        if request_id and (existing := Task.objects.for_user(user).filter(request_id=request_id).first()):
            return _task_data(existing)

        _check_repeats(repeats)
        task = Task(
            owner=user,
            request_id=request_id,
            title=_clean_title(title),
            details=details.strip(),
            due_date=_parse_date(due_date, "due_date"),
            repeats=repeats.strip(),
            effort=effort,
            blocked_by=self._blocker(blocked_by),
        )
        if show_after:
            task.show_after = _parse_date(show_after, "show_after")
        try:
            with transaction.atomic():
                task.save()
        except IntegrityError:
            # A retry with the same request_id raced us and won
            if request_id and (existing := Task.objects.for_user(user).filter(request_id=request_id).first()):
                return _task_data(existing)
            raise
        return _task_data(task)

    def update_task(
        self,
        task_id: int,
        title: str | None = None,
        due_date: str | None = None,
        repeats: str | None = None,
        effort: int | None = None,
        show_after: str | None = None,
        blocked_by: int | None = None,
        details: str | None = None,
    ) -> dict:
        """Change details of one of my tasks. Leave out anything that shouldn't change.

        Pass an empty string for details, due_date or repeats, or 0 for blocked_by, to clear them.
        To move a task between todo, doing, done and canceled, use change_task_state.
        """
        task = self._task(task_id)
        changed = []
        if title is not None:
            task.title = _clean_title(title)
            changed.append("title")
        if details is not None:
            task.details = details.strip()
            changed.append("details")
        if due_date is not None:
            task.due_date = _parse_date(due_date, "due_date")
            changed.append("due_date")
        if repeats is not None:
            _check_repeats(repeats)
            task.repeats = repeats.strip()
            changed.append("repeats")
        if effort is not None:
            task.effort = effort
            changed.append("effort")
        if show_after is not None:
            task.show_after = _parse_date(show_after, "show_after") or timezone.localdate()
            changed.append("show_after")
        if blocked_by is not None:
            task.blocked_by = self._blocker(blocked_by, task)
            changed.append("blocked_by")
        if changed:
            # Only write what changed, so a state change or edit happening at the same time isn't overwritten.
            # (With update_fields, a task deleted in the meantime errors instead of being recreated.)
            task.save(update_fields=[*changed, "last_updated"])
        return _task_data(task)

    def change_task_state(self, task_id: int, action: TaskAction) -> dict:
        """Move one of my tasks along: "start" (todo to doing), "done", "cancel", or "back_to_todo" (from doing).

        Marking a repeating task done also schedules its next copy; that's returned as next_task.
        """
        try:
            task, next_task = self._task(task_id).apply_transition(ACTIONS[action])
        except TransitionError as e:
            if not e.state:  # e.g. repeats that can't be scheduled; the message says what to fix
                raise ValueError(f"{e} Use update_task to change it.") from None
            allowed = ", ".join(a for a, name in ACTIONS.items() if name in e.available)
            raise ValueError(
                f"Can't {action.replace('_', ' ')} a task that is {e.state}. From here you can: {allowed or 'nothing'}"
            ) from None

        result = {"task": _task_data(task)}
        if next_task is not None:
            result["next_task"] = _task_data(next_task)
        return result
