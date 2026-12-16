# Standard Library
from collections import defaultdict
from datetime import timedelta

# Django
from django.utils import timezone

# Third Party
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

# Locals
from .jobs import archive_finished_tasks
from .models import Sprint, Task, TransitionError
from .permissions import IsOwner
from .serializers import SprintSerializer, TaskSerializer


class ArchiveTaskListView(mixins.ListModelMixin, viewsets.GenericViewSet):
    """API endpoint that shows a list of archived tasks."""

    serializer_class = TaskSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]

    def get_queryset(self):
        """This view should return a list of archived tasks for the currently
        authenticated user."""
        return Task.objects.for_user(self.request.user).filter(archived=Task.ARCHIVE_STATE_ARCHIVED)


class TaskViewSet(viewsets.ModelViewSet):
    """API endpoint that allows tasks to be views or edited."""

    serializer_class = TaskSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    def get_queryset(self):
        """This view should return a list of all tasks for the currently
        authenticated user."""
        tasks = Task.objects.for_user(self.request.user).exclude(archived=Task.ARCHIVE_STATE_ARCHIVED)
        if self.action == "list":
            # Hide tasks until their show_after day in the list, but let them be fetched, edited and
            # moved by id (e.g. from the upcoming list)
            tasks = tasks.filter(show_after__lte=timezone.localdate())
        return tasks

    @action(detail=False)
    def upcoming(self, request):
        """Tasks hidden until a later date (show_after in the future), soonest first.

        These are mostly the next copies of repeating tasks; the main list leaves them out until their day.
        """
        tasks = (
            Task.objects.for_user(request.user)
            .exclude(archived=Task.ARCHIVE_STATE_ARCHIVED)
            .filter(show_after__gt=timezone.localdate())
            .order_by("show_after", "position", "pk")
        )
        page = self.paginate_queryset(tasks)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(tasks, many=True).data)

    @action(detail=True)
    def todo(self, request, pk=None):
        return self._transition("todo")

    @action(detail=True)
    def do(self, request, pk=None):
        return self._transition("do")

    @action(detail=True)
    def done(self, request, pk=None):
        return self._transition("done")

    @action(detail=True)
    def cancel(self, request, pk=None):
        return self._transition("cancel")

    def _transition(self, name):
        try:
            task, _ = self.get_object().apply_transition(name)
        except TransitionError as e:
            return Response(
                {"error": str(e), "available_state_transitions": e.available, "status": False},
                status=400,
            )
        return Response({"task": self.get_serializer(task).data, "status": True})

    @action(detail=True)
    def archive(self, request, pk=None):
        task = self.get_object()
        task.archive()
        task.save()

        serializer = self.get_serializer(task)

        return Response({"task": serializer.data, "status": True})

    @action(detail=False, methods=["POST"])
    def position(self, request):
        for pair in request.data.get("positions"):
            task = Task.objects.get(pk=pair.get("id"))
            task.position = pair.get("position")
            task.save()

        return Response({"ok": "ok"})

    @action(detail=False)
    def transitions(self, request):
        task = Task()
        transitions = defaultdict(lambda: {"sources": set(), "target": "", "name": ""})

        for t in task.get_all_state_transitions():
            transitions[t.target]["sources"].add(t.source)
            transitions[t.target]["target"] = t.target
            transitions[t.target]["name"] = t.name

        return Response({"transitions": [transitions[t] for t in Task.STATES]})

    def _all_states(self):
        task = Task()
        states = defaultdict(
            lambda: {
                "sources": set(),
                "transitions": set(),
                "destination": set(),
                "name": "",
            }
        )

        for state in Task.STATES:
            states[state]["name"] = state

        for t in task.get_all_state_transitions():
            states[t.target]["sources"].add(t.source)
            states[t.source]["destination"].add(t.target)
            states[t.target]["transitions"].add(t.name)

        return [states[s] for s in states if states[s]["name"] != ""]

    @action(detail=False)
    def actions(self, request):
        return Response(["archive"])

    @action(detail=False)
    def states(self, request):
        return Response({"states": [s for s in self._all_states() if s["name"] not in Task.HIDDEN_STATES]})

    @action(detail=False)
    def hidden_states(self, request):
        return Response({"states": [s for s in self._all_states() if s["name"] in Task.HIDDEN_STATES]})

    @action(detail=False)
    def due_date_states(self, request):
        return Response({"states": list(Task.STATES_DUE_DATE_MATTERS)})

    # Archiving now also runs daily for everyone (manage.py auto_archive, from cron in app.json). This stays
    # until the frontend stops calling it on load; GET stays for now so existing callers keep working.
    @action(detail=False, methods=["get", "post"])
    def auto_archive(self, request):
        try:
            days = int(request.query_params.get("days", request.data.get("days", 3)))
        except TypeError, ValueError:
            return Response({"days": ["Must be a whole number of days."]}, status=400)
        if days < 0:
            return Response({"days": ["Can't be negative."]}, status=400)
        count = archive_finished_tasks(days, owner=request.user)
        before = timezone.localdate() - timedelta(days=days)
        return Response({"ok": True, "count": count, "before": before})


class SprintViewSet(viewsets.ModelViewSet):
    """API endpoint that allows Sprints to be views or edited."""

    serializer_class = SprintSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    def get_queryset(self):
        """This view should return a list of all tasks for the currently
        authenticated user."""
        return Sprint.objects.for_user(self.request.user).order_by("-created")
