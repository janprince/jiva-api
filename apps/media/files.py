"""Links to media files kept in our own storage."""

from django.conf import settings

from apps.core import storage


def file_url(asset) -> str | None:
    """A file in our own storage: a link that expires for a members-only file,
    the public address otherwise. None for YouTube and Vimeo, or when storage
    is not set up. Call only after access was checked."""
    if asset is None or asset.provider != asset.Provider.R2 or not asset.storage_key:
        return None
    try:
        if asset.is_private:
            return storage.download_url(asset.storage_key, expires=60 * 60)
        return storage.public_url(asset.storage_key) if settings.R2_PUBLIC_URL else None
    except storage.StorageError:
        return None
