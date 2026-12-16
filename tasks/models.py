# Standard Library
from contextlib import suppress
from datetime import datetime

# Django
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

# Third Party
from django_fsm import FSMField, TransitionNotAllowed, transition
from django_fsm_log.models import StateLog
from recurrent.event_parser import RecurringEvent

# First Party
from utils import SaveContextManagerMixin
from utils.models import OwnedTimeStampedModel


class StateMixin:
    def get_available_state_transitions(self):
        raise NotImplementedError("Subclasses must implement get_available_state_transitions()")

    @property
    def available_state_transitions(self):
        return [i.name for i in self.get_available_state_transitions()]


def validate_repeats(value: str) -> None:
    """Task.done() schedules the next copy with ``RecurringEvent.parse(f"in {repeats}")``.

    Only gaps like "3 days", "2 weeks" or "1 month" give a date; others give an RRULE string
    ("every tuesday") or nothing ("month"), which would break marking the task done.
    """
    if value and not isinstance(RecurringEvent(now_date=datetime.now()).parse(f"in {value}"), datetime):
        raise ValidationError(
            _("Can't understand %(value)r. Use a gap like '3 days', '2 weeks' or '1 month'."),
            params={"value": value},
        )


class TransitionError(Exception):
    """A state change that isn't allowed right now. ``available`` lists the transitions that are."""

    def __init__(self, message: str, available: list[str], state: str = ""):
        super().__init__(message)
        self.available = available
        self.state = state


class Task(StateMixin, OwnedTimeStampedModel, SaveContextManagerMixin):
    ARCHIVE_STATE_ACTIVE = "active"
    ARCHIVE_STATE_ARCHIVED = "archived"
    ARCHIVE_STATES = [
        ARCHIVE_STATE_ACTIVE,
        ARCHIVE_STATE_ARCHIVED,
    ]

    STATE_DRAFT = "draft"
    STATE_TODO = "todo"
    STATE_DOING = "doing"
    STATE_DONE = "done"
    STATE_CANCELED = "canceled"

    STATES = [
        STATE_TODO,
        STATE_DOING,
        STATE_DONE,
        STATE_CANCELED,
    ]

    STATES_DUE_DATE_MATTERS = [
        STATE_TODO,
        STATE_DOING,
    ]

    HIDDEN_STATES = []

    title = models.CharField(_("Title"), max_length=255)
    details = models.TextField(_("Details"), blank=True, default="", db_default="")
    due_date = models.DateField(_("Due Date"), blank=True, null=True, default=None)
    show_after = models.DateField(_("Show After"), default=timezone.localdate)
    effort = models.IntegerField(_("Effort"), default=0)
    blocked_by = models.ForeignKey("Task", related_name="blocks", on_delete=models.SET_NULL, null=True, blank=True)
    completed = models.DateTimeField(_("Completed on"), blank=True, null=True)
    repeats = models.CharField(_("Repeats"), max_length=255, blank=True, default="", validators=[validate_repeats])

    archived = FSMField(
        _("Archived"),
        default=ARCHIVE_STATE_ACTIVE,
        choices=list(zip(ARCHIVE_STATES, ARCHIVE_STATES)),
        protected=True,
    )  # type: ignore

    state = FSMField(
        _("State"),
        default=STATE_TODO,
        choices=list(zip(STATES, STATES)),
        protected=True,
    )  # type: ignore

    position = models.PositiveIntegerField(default=0, blank=False, null=False)
    # Set by API clients that may retry a create, so the retry finds the first task instead of adding another
    request_id = models.CharField(_("Request ID"), max_length=64, blank=True, default="", editable=False)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"],
                condition=~Q(request_id=""),
                name="unique_task_request_id_per_owner",
            ),
        ]

    STATE_TRANSITIONS = ["todo", "do", "done", "cancel"]

    def __str__(self):
        return f"{self.title}"

    def apply_transition(self, name: str) -> tuple[Task, Task | None]:
        """Run a state transition and save it. Returns the updated task, and the next copy if it repeats.

        The row is locked for the change, so two requests can't both complete a repeating task and
        each schedule a next copy. Raises TransitionError if the move isn't allowed.
        """
        if name not in self.STATE_TRANSITIONS:
            raise TransitionError(f"Unknown transition {name!r}", self.available_state_transitions)

        with transaction.atomic():
            task = type(self).objects.select_for_update().get(pk=self.pk)
            if name == "done" and task.repeats:
                try:
                    validate_repeats(task.repeats)
                except ValidationError as e:
                    raise TransitionError(
                        f"This task repeats {task.repeats!r}, which can't be scheduled. Change it before marking it done.",
                        task.available_state_transitions,
                    ) from e
            try:
                getattr(task, name)()
            except TransitionNotAllowed as e:
                raise TransitionError(
                    f"Can't {name} a task that is {task.state}", task.available_state_transitions, task.state
                ) from e
            task.save()

        return task, getattr(task, "next_task", None)

    @classmethod
    def auto_archive(cls, before, owner=None):
        """Archive done and cancelled tasks finished on or before the date ``before``; only ``owner``'s if given.

        Finished tasks with no ``completed`` (e.g. cancelled before cancel() recorded it) fall back to when
        they were last updated.
        Returns how many tasks this call archived.
        """
        if isinstance(before, datetime):
            before = before.date()
        # Compare dates, so anything finished during the cutoff day counts too
        finished = Q(state__in=[cls.STATE_DONE, cls.STATE_CANCELED], completed__date__lte=before) | Q(
            state__in=[cls.STATE_DONE, cls.STATE_CANCELED], completed__isnull=True, last_updated__date__lte=before
        )
        candidates = cls.objects.filter(finished).exclude(archived=cls.ARCHIVE_STATE_ARCHIVED)
        if owner is not None:
            candidates = candidates.filter(owner=owner)

        count = 0
        for pk in candidates.values_list("pk", flat=True):
            with transaction.atomic():
                # Lock and re-check, so a task archived by another run, or reopened or edited, meanwhile is skipped
                task = (
                    cls.objects.select_for_update().filter(finished, pk=pk, archived=cls.ARCHIVE_STATE_ACTIVE).first()
                )
                if task is None:
                    continue
                with suppress(TransitionNotAllowed):
                    task.archive()
                    # Only write the archive state, so an edit made meanwhile isn't overwritten
                    task.save(update_fields=["archived", "last_updated"])
                    count += 1
        return count

    @property
    def previous_state(self):
        type_id = ContentType.objects.get_for_model(self)
        state_log = StateLog.objects.all().filter(object_id=self.pk, content_type_id=type_id).order_by("-timestamp")

        try:
            return state_log[0].source_state
        except IndexError:
            return None

    @transition(field=state, source=[STATE_DRAFT, STATE_DOING], target=STATE_TODO)  # type: ignore
    def todo(self):
        pass

    @transition(field=state, source=STATE_TODO, target=STATE_DOING)
    def do(self):
        pass

    @transition(field=state, source=[STATE_TODO, STATE_DOING], target=STATE_DONE)  # type: ignore
    def done(self):
        self.completed = timezone.make_aware(datetime.now())

        if self.repeats != "":
            next = self.__class__(
                title=self.title,
                details=self.details,
                effort=self.effort,
                owner=self.owner,
                repeats=self.repeats,
            )
            r = RecurringEvent(now_date=self.completed)
            next.show_after = r.parse(f"in {self.repeats}").date()

            next.save()
            self.next_task = next

    @transition(
        field=state,
        source=[STATE_DRAFT, STATE_TODO, STATE_DOING],  # type: ignore
        target=STATE_CANCELED,
    )
    def cancel(self):
        self.completed = timezone.now()

    @transition(
        field=archived,
        source=ARCHIVE_STATE_ACTIVE,
        target=ARCHIVE_STATE_ARCHIVED,
        conditions=[lambda self: self.state in [self.STATE_DONE, self.STATE_CANCELED]],
    )  # type: ignore
    def archive(self):
        pass


class Sprint(StateMixin, OwnedTimeStampedModel):
    STATE_PLANNING = "planning"
    STATE_IN_PROGRESS = "in progress"
    STATE_FINISHED = "finished"
    STATE_CANCELED = "canceled"

    STATES = [
        STATE_PLANNING,
        STATE_IN_PROGRESS,
        STATE_FINISHED,
        STATE_CANCELED,
    ]

    title = models.CharField(_("Title"), max_length=255)

    state = FSMField(
        _("State"),
        default=STATE_PLANNING,
        choices=list(zip(STATES, STATES)),
        protected=True,
    )  # type: ignore
    started = models.DateTimeField(_("Started"), editable=False, null=True, blank=True)
    finished = models.DateTimeField(_("Finished"), editable=False, null=True, blank=True)

    tasks = models.ManyToManyField(Task)

    def __str__(self):
        return f"{self.title}"

    @transition(field=state, source=STATE_PLANNING, target=STATE_IN_PROGRESS)
    def start(self):
        self.started = datetime.now()

    @transition(field=state, source=STATE_IN_PROGRESS, target=STATE_FINISHED)
    def finish(self):
        self.finished = datetime.now()

    @transition(field=state, source=STATE_PLANNING, target=STATE_CANCELED)
    def cancel(self):
        pass
