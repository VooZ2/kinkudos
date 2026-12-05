import logging

from django.core.files.storage import storages
from django.db import transaction

from .models import PendingMediaDeletion

logger = logging.getLogger(__name__)


def _delete_pending_media_file(record_id):
    try:
        record = PendingMediaDeletion.objects.get(pk=record_id)
    except PendingMediaDeletion.DoesNotExist:
        return True

    try:
        storages[record.storage_alias].delete(record.name)
    except Exception as exc:
        # Keep the row so the daily maintenance command can retry this private file.
        logger.warning(
            "Could not delete pending media file (record %s, error %s).",
            record.pk,
            type(exc).__name__,
        )
        return False

    record.delete()
    return True


def queue_media_file_deletion(name, *, storage_alias="default"):
    if not name:
        return None
    record, _created = PendingMediaDeletion.objects.get_or_create(
        storage_alias=storage_alias,
        name=name,
    )
    transaction.on_commit(lambda: _delete_pending_media_file(record.pk))
    return record


def retry_pending_media_deletions():
    deleted = 0
    failed = 0
    record_ids = PendingMediaDeletion.objects.values_list("pk", flat=True)
    for record_id in record_ids.iterator():
        if _delete_pending_media_file(record_id):
            deleted += 1
        else:
            failed += 1
    return deleted, failed
