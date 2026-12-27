"""
File storage on Cloudflare R2 (S3-compatible), with links signed for a few
minutes (AWS Signature Version 4, query form), so file bytes never pass
through the API.

- The private bucket holds staff-only documents (files kept on a person);
  they are downloaded only through signed links.
- The public bucket holds website and app images; staff upload through a
  signed link and the image is then served from R2_PUBLIC_URL.

Tests replace `request` and `exchange` (the only network calls: deleting, and
moving the old portal's files) and never need real credentials; signing itself
is pure.
"""

import datetime as dt
import hashlib
import hmac
import secrets
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

REGION = "auto"  # what R2 expects


class StorageError(Exception):
    pass


def _credentials() -> bool:
    return bool(settings.R2_ENDPOINT and settings.R2_ACCESS_KEY_ID and settings.R2_SECRET_ACCESS_KEY)


def is_configured() -> bool:
    return _credentials() and bool(settings.R2_PRIVATE_BUCKET)


def public_is_configured() -> bool:
    return _credentials() and bool(settings.R2_PUBLIC_BUCKET and settings.R2_PUBLIC_URL)


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def presign(method: str, *, host: str, path: str, access_key: str, secret_key: str, region: str,
            expires: int, now: dt.datetime | None = None, scheme: str = "https", extra: dict | None = None) -> str:
    """A SigV4 query-signed URL for `method` on https://host/path. `extra` are
    more query values to sign."""
    now = now or dt.datetime.now(dt.UTC)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{day}/{region}/s3/aws4_request"
    canonical_uri = urllib.parse.quote(path, safe="/~")
    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
        **(extra or {}),
    }
    canonical_query = "&".join(f"{urllib.parse.quote(k, safe='~')}={urllib.parse.quote(v, safe='~')}"
                               for k, v in sorted(query.items()))
    canonical_request = "\n".join([method, canonical_uri, canonical_query, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(f"AWS4{secret_key}".encode(), day), region), "s3"), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{scheme}://{host}{canonical_uri}?{canonical_query}&X-Amz-Signature={signature}"


def _url(method: str, key: str, expires: int, *, public: bool = False, extra: dict | None = None) -> str:
    if not (public_is_configured() if public else is_configured()):
        raise StorageError("File storage is not set up (R2_* settings).")
    endpoint = urllib.parse.urlsplit(settings.R2_ENDPOINT)
    bucket = settings.R2_PUBLIC_BUCKET if public else settings.R2_PRIVATE_BUCKET
    return presign(method, host=endpoint.netloc, path=f"/{bucket}/{key}",
                   access_key=settings.R2_ACCESS_KEY_ID, secret_key=settings.R2_SECRET_ACCESS_KEY,
                   region=REGION, expires=expires, scheme=endpoint.scheme or "https", extra=extra)


def new_key(prefix: str, filename: str) -> str:
    """An unguessable key that keeps the file's extension, e.g. person-files/<id>/<random>.pdf."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ext = "".join(c for c in ext if c.isalnum())[:10]
    return f"{prefix.strip('/')}/{secrets.token_urlsafe(18)}{'.' + ext if ext else ''}"


def upload_url(key: str, expires: int = 15 * 60) -> str:
    """Where the client PUTs the file's bytes."""
    return _url("PUT", key, expires)


def download_url(key: str, expires: int = 5 * 60, filename: str = "") -> str:
    """Opens in the browser when it can; saved under `filename`, not the key."""
    extra = {"response-content-disposition": f"inline; filename*=UTF-8''{urllib.parse.quote(filename, safe='')}"} \
        if filename else None
    return _url("GET", key, expires, extra=extra)


def public_upload_url(key: str, expires: int = 15 * 60) -> str:
    """Where staff PUT a website or app image."""
    return _url("PUT", key, expires, public=True)


def public_url(key: str) -> str:
    """Where everyone sees an image in the public bucket."""
    return f"{settings.R2_PUBLIC_URL.rstrip('/')}/{key}"


def request(method: str, url: str, timeout: float = 10) -> int:
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec: our own signed R2 URL
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, TimeoutError) as exc:
        raise StorageError(f"Could not reach file storage: {exc}") from exc


def delete(key: str) -> None:
    status = request("DELETE", _url("DELETE", key, 60))
    if status not in (200, 204, 404):
        raise StorageError(f"File storage refused to delete the file ({status}).")


def exchange(method: str, url: str, body: bytes | None = None, timeout: float = 60) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec: our own signed R2 URL
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, TimeoutError) as exc:
        raise StorageError(f"Could not reach file storage: {exc}") from exc


def copy_to_private(key: str) -> int:
    """Copy one file from the public bucket to the private one under the same
    key, read it back to be sure, and return its size. The original stays.
    Only for the old portal's few files (`copy_person_files`)."""
    status, body = exchange("GET", _url("GET", key, 300, public=True))
    if status != 200:
        raise StorageError(f"The original could not be read ({status}).")
    status, _ = exchange("PUT", _url("PUT", key, 300), body)
    if status not in (200, 201):
        raise StorageError(f"The private bucket refused the copy ({status}).")
    status, copy = exchange("GET", _url("GET", key, 300))
    if status != 200 or copy != body:
        raise StorageError("The copy does not match the original.")
    return len(body)
