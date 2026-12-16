# Django
from django.core.management.base import BaseCommand

# First Party
from tasks.jobs import DEFAULT_ARCHIVE_AFTER_DAYS, archive_finished_tasks


class Command(BaseCommand):
    help = "Archive every user's done and cancelled tasks finished at least --days days ago (run daily from cron)"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=DEFAULT_ARCHIVE_AFTER_DAYS)

    def handle(self, *args, days, **options):
        count = archive_finished_tasks(days)
        self.stdout.write(self.style.SUCCESS(f"Archived {count} task{'' if count == 1 else 's'}"))
