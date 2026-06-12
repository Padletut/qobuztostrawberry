"""Fetch Qobuz playlists and convert them to Strawberry-compatible XSPF."""

from __future__ import annotations

import configparser
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


API_URL = "https://www.qobuz.com/api.json/0.2"
XSPF_NS = "http://xspf.org/ns/0/"
DEFAULT_CONFIG_PATHS = (
    Path("~/.var/app/org.strawberrymusicplayer.strawberry/config/strawberry/strawberry.conf"),
    Path("~/.config/strawberry/strawberry.conf"),
)


class QobuzError(RuntimeError):
    """Raised when credentials or data cannot be retrieved from Qobuz."""


@dataclass(frozen=True)
class Credentials:
    """Qobuz API credentials and their source."""

    app_id: str
    user_auth_token: str | None
    source: str


def extract_playlist_id(value: str | int) -> int:
    """Extract a numeric playlist ID from an ID or Qobuz playlist URL."""
    text = str(value).strip().rstrip("/")
    if text.isdigit():
        return int(text)

    match = re.search(r"(?:^|/)playlist/(\d+)(?:[/?#]|$)", text)
    if match:
        return int(match.group(1))
    raise ValueError(f"Invalid Qobuz playlist ID or URL: {value}")


def load_credentials(config_path: Path | None = None) -> Credentials:
    """Load Qobuz credentials from the environment or Strawberry config."""
    env_app_id = os.environ.get("QOBUZ_APP_ID", "").strip()
    env_token = os.environ.get("QOBUZ_USER_AUTH_TOKEN", "").strip() or None
    if env_app_id:
        return Credentials(env_app_id, env_token, "environment variables")

    paths = (config_path,) if config_path else DEFAULT_CONFIG_PATHS
    for candidate in paths:
        path = candidate.expanduser()
        if not path.is_file():
            continue

        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(path, encoding="utf-8")
        except (OSError, configparser.Error) as exc:
            raise QobuzError(f"Could not read the Strawberry configuration {path}: {exc}") from exc

        app_id = parser.get("Qobuz", "app_id", fallback="").strip()
        token = parser.get("Qobuz", "user_auth_token", fallback="").strip() or None
        if app_id:
            return Credentials(app_id, token, str(path))

    if config_path:
        detail = f" in {config_path.expanduser()}"
    else:
        detail = " in a default location"
    raise QobuzError(
        "Could not find a Qobuz app_id"
        f"{detail}. Log in to Qobuz in Strawberry first, or set QOBUZ_APP_ID."
    )


class QobuzClient:
    """Minimal client for retrieving playlists from the Qobuz API."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        timeout: float = 30,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        self.credentials = credentials
        self.timeout = timeout
        self.opener = opener

    def _get(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        query = {**params, "app_id": self.credentials.app_id}
        request = Request(
            f"{API_URL}/{resource}?{urlencode(query)}",
            headers={
                "X-App-Id": self.credentials.app_id,
                **(
                    {"X-User-Auth-Token": self.credentials.user_auth_token}
                    if self.credentials.user_auth_token
                    else {}
                ),
            },
        )

        try:
            with self.opener(request, timeout=self.timeout) as response:
                data = json.load(response)
        except HTTPError as exc:
            message = _http_error_message(exc)
            raise QobuzError(f"Qobuz returned HTTP {exc.code}: {message}") from exc
        except URLError as exc:
            raise QobuzError(f"Could not connect to Qobuz: {exc.reason}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise QobuzError(f"Could not read the response from Qobuz: {exc}") from exc

        if not isinstance(data, dict):
            raise QobuzError("Qobuz returned an invalid response.")
        if {"code", "message"}.issubset(data):
            raise QobuzError(f"Qobuz error {data['code']}: {data['message']}")
        return data

    def get_playlist(self, playlist_id: int, *, page_size: int = 500) -> dict[str, Any]:
        """Fetch a playlist and all its paginated tracks."""
        items: list[dict[str, Any]] = []
        playlist: dict[str, Any] | None = None
        offset = 0

        while True:
            page = self._get(
                "playlist/get",
                {
                    "playlist_id": playlist_id,
                    "extra": "tracks",
                    "limit": page_size,
                    "offset": offset,
                },
            )
            if playlist is None:
                playlist = page

            tracks = page.get("tracks")
            if not isinstance(tracks, dict):
                raise QobuzError("The Qobuz response is missing the playlist tracks.")

            page_items = tracks.get("items", [])
            if not isinstance(page_items, list):
                raise QobuzError("The Qobuz response has an invalid track list format.")
            items.extend(item for item in page_items if isinstance(item, dict))

            total = _as_int(
                tracks.get("total"),
                default=_as_int(page.get("tracks_count"), default=len(items)),
            )
            offset += len(page_items)
            if not page_items or offset >= total:
                break

        assert playlist is not None
        playlist["tracks"] = {
            **(playlist.get("tracks") if isinstance(playlist.get("tracks"), dict) else {}),
            "items": items,
            "offset": 0,
            "total": len(items),
        }
        return playlist


def playlist_to_xspf(playlist: dict[str, Any]) -> tuple[bytes, int]:
    """Convert Qobuz playlist data to XSPF bytes and return the skipped count."""
    ET.register_namespace("", XSPF_NS)
    root = ET.Element(_tag("playlist"), {"version": "1"})
    ET.SubElement(root, _tag("title")).text = str(
        playlist.get("name") or playlist.get("title") or "Qobuz playlist"
    )
    track_list = ET.SubElement(root, _tag("trackList"))

    skipped = 0
    for raw_item in _playlist_items(playlist):
        item = raw_item.get("track", raw_item)
        if not isinstance(item, dict) or not item.get("id"):
            skipped += 1
            continue

        track = ET.SubElement(track_list, _tag("track"))
        _add_text(track, "location", f"qobuz%3A{item['id']}")
        _add_text(track, "title", item.get("title"))
        _add_text(track, "creator", _artist_name(item))

        album = item.get("album")
        if isinstance(album, dict):
            _add_text(track, "album", album.get("title"))

        duration_seconds = _as_int(item.get("duration"), default=0)
        if duration_seconds > 0:
            _add_text(track, "duration", duration_seconds * 1000)

        track_number = _as_int(item.get("track_number"), default=0)
        if track_number > 0:
            _add_text(track, "trackNum", track_number)

        image = _image_url(item)
        if image:
            _add_text(track, "image", image)

    ET.indent(root, space="  ")
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    xml = xml.replace(
        b"<?xml version='1.0' encoding='utf-8'?>",
        b'<?xml version="1.0" encoding="UTF-8"?>',
        1,
    )
    return xml + b"\n", skipped


def write_xspf(playlist: dict[str, Any], output: Path) -> tuple[int, int]:
    """Write a playlist to XSPF and return written and skipped track counts."""
    xml, skipped = playlist_to_xspf(playlist)
    output.write_bytes(xml)
    return len(_playlist_items(playlist)) - skipped, skipped


def _playlist_items(playlist: dict[str, Any]) -> list[dict[str, Any]]:
    tracks = playlist.get("tracks")
    if not isinstance(tracks, dict):
        return []
    items = tracks.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _artist_name(item: dict[str, Any]) -> str | None:
    for key in ("performer", "artist"):
        artist = item.get(key)
        if isinstance(artist, dict) and artist.get("name"):
            return str(artist["name"])

    album = item.get("album")
    if isinstance(album, dict):
        artist = album.get("artist")
        if isinstance(artist, dict) and artist.get("name"):
            return str(artist["name"])
    return None


def _image_url(item: dict[str, Any]) -> str | None:
    album = item.get("album")
    if not isinstance(album, dict):
        return None
    image = album.get("image")
    if not isinstance(image, dict):
        return None
    for size in ("large", "thumbnail", "small"):
        if image.get(size):
            return str(image[size])
    return None


def _add_text(parent: ET.Element, name: str, value: Any) -> None:
    if value is not None and str(value):
        ET.SubElement(parent, _tag(name)).text = str(value)


def _tag(name: str) -> str:
    return f"{{{XSPF_NS}}}{name}"


def _as_int(value: Any, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _http_error_message(exc: HTTPError) -> str:
    try:
        data = json.load(exc)
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except (OSError, ValueError):
        pass
    return exc.reason
