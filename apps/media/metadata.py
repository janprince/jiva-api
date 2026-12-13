"""Metadata from the two supported video providers. No arbitrary URL fetches."""

import json
import re
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from django.conf import settings

YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
VIMEO_ID = re.compile(r"[0-9]{6,12}(?:/[A-Fa-f0-9]{6,20})?")
DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def supports(provider: str, video_id: str) -> bool:
    if provider == "YOUTUBE":
        return bool(YOUTUBE_ID.fullmatch(video_id))
    return provider == "VIMEO" and bool(VIMEO_ID.fullmatch(video_id))


def request_json(url: str) -> dict:
    with urlopen(url, timeout=3) as response:
        data = json.loads(response.read(262144))
    return data if isinstance(data, dict) else {}


def _request(url: str) -> dict:
    try:
        return request_json(url)
    except (URLError, OSError, ValueError):
        return {}


def _seconds(iso: str) -> int | None:
    match = DURATION.fullmatch(iso)
    if not match:
        return None
    d, h, m, s = (int(v or 0) for v in match.groups())
    return d * 86400 + h * 3600 + m * 60 + s or None


def _image(value) -> str | None:
    if not isinstance(value, str) or len(value) > 500:
        return None
    try:
        url = urlsplit(value)
        return value if url.scheme == "https" and url.hostname else None
    except ValueError:
        return None


def lookup(provider: str, video_id: str) -> dict | None:
    if not supports(provider, video_id):
        return None
    if provider == "YOUTUBE":
        video_url = "https://www.youtube.com/watch?" + urlencode({"v": video_id})
        endpoint = "https://www.youtube.com/oembed?" + urlencode({"url": video_url, "format": "json"})
        key = settings.YOUTUBE_API_KEY
        if key:
            query = urlencode({"part": "snippet,contentDetails", "id": video_id, "key": key})
            items = _request("https://www.googleapis.com/youtube/v3/videos?" + query).get("items")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                item = items[0]
                snippet = item.get("snippet")
                details = item.get("contentDetails")
                return {
                    "title": str(snippet.get("title") or "")[:200] if isinstance(snippet, dict) else "",
                    "duration_sec": _seconds(str(details.get("duration", ""))) if isinstance(details, dict) else None,
                    "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                }
    else:
        endpoint = "https://vimeo.com/api/oembed.json?" + urlencode({"url": f"https://vimeo.com/{video_id}"})
    data = _request(endpoint)
    if not data:
        return None
    seconds = data.get("duration")
    return {
        "title": str(data.get("title") or "")[:200],
        "duration_sec": seconds if type(seconds) is int and 0 < seconds <= 2147483647 else None,
        "thumbnail": _image(data.get("thumbnail_url")),
    }
