from django.core.management.base import BaseCommand

from economy.media_cleanup import retry_pending_media_deletions


class Command(BaseCommand):
    help = "Retry deletion of private media files left by storage failures."

    def handle(self, *args, **options):
        deleted, failed = retry_pending_media_deletions()
        self.stdout.write(
            self.style.SUCCESS(
                f"Deleted {deleted} pending media file(s); {failed} still need retry."
            )
        )
