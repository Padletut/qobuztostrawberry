import configparser
import io
import json
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

from qobuz_to_strawberry.core import (
    Credentials,
    QobuzClient,
    XSPF_NS,
    extract_playlist_id,
    load_credentials,
    playlist_to_xspf,
)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class CoreTests(unittest.TestCase):
    def test_extract_playlist_id_accepts_id_and_url(self):
        self.assertEqual(extract_playlist_id("34372277"), 34372277)
        self.assertEqual(
            extract_playlist_id("https://open.qobuz.com/playlist/34372277"),
            34372277,
        )

    def test_load_credentials_from_strawberry_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "strawberry.conf"
            parser = configparser.ConfigParser()
            parser["Qobuz"] = {"app_id": "123", "user_auth_token": "secret"}
            with path.open("w", encoding="utf-8") as config:
                parser.write(config)

            credentials = load_credentials(path)

        self.assertEqual(credentials.app_id, "123")
        self.assertEqual(credentials.user_auth_token, "secret")

    def test_get_playlist_fetches_all_pages(self):
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, timeout))
            offset = 0 if "offset=0" in request.full_url else 1
            payload = {
                "name": "Test",
                "tracks": {
                    "total": 2,
                    "items": [{"id": offset + 1}],
                },
            }
            return FakeResponse(json.dumps(payload).encode())

        playlist = QobuzClient(
            Credentials("app", "token", "test"),
            opener=opener,
        ).get_playlist(42, page_size=1)

        self.assertEqual([item["id"] for item in playlist["tracks"]["items"]], [1, 2])
        self.assertEqual(len(calls), 2)

    def test_get_playlist_uses_top_level_track_count_as_fallback(self):
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, timeout))
            offset = 0 if "offset=0" in request.full_url else 1
            payload = {
                "name": "Test",
                "tracks_count": 2,
                "tracks": {"items": [{"id": offset + 1}]},
            }
            return FakeResponse(json.dumps(payload).encode())

        playlist = QobuzClient(
            Credentials("app", "token", "test"),
            opener=opener,
        ).get_playlist(42, page_size=1)

        self.assertEqual([item["id"] for item in playlist["tracks"]["items"]], [1, 2])
        self.assertEqual(len(calls), 2)

    def test_playlist_to_xspf_matches_strawberry_qobuz_location(self):
        playlist = {
            "name": "Playlist 1",
            "tracks": {
                "items": [
                    {
                        "id": 489359,
                        "title": "Freestyler",
                        "duration": 247,
                        "track_number": 1,
                        "performer": {"name": "Bomfunk MC's"},
                        "album": {
                            "title": "Freestyler",
                            "image": {"large": "https://example.test/cover.jpg"},
                        },
                    }
                ]
            },
        }

        xml, skipped = playlist_to_xspf(playlist)
        root = ET.fromstring(xml)
        namespace = {"x": XSPF_NS}
        track = root.find("x:trackList/x:track", namespace)

        self.assertEqual(skipped, 0)
        self.assertIsNotNone(track)
        self.assertEqual(track.findtext("x:location", namespaces=namespace), "qobuz%3A489359")
        self.assertEqual(track.findtext("x:duration", namespaces=namespace), "247000")
        self.assertEqual(track.findtext("x:creator", namespaces=namespace), "Bomfunk MC's")


if __name__ == "__main__":
    unittest.main()
