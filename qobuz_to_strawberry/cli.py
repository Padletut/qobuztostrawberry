"""Command-line interface for exporting Qobuz playlists."""

from __future__ import annotations

import argparse
from pathlib import Path

from .core import QobuzClient, QobuzError, extract_playlist_id, load_credentials, write_xspf


def build_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Export a Qobuz playlist to Strawberry-compatible XSPF."
    )
    parser.add_argument("playlist", help="Qobuz playlist ID or URL")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("playlist.xspf"),
        help="XSPF file to create (default: playlist.xspf)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="path to strawberry.conf; default locations are detected automatically",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the playlist export command."""
    args = build_parser().parse_args(argv)
    try:
        playlist_id = extract_playlist_id(args.playlist)
        credentials = load_credentials(args.config)
        playlist = QobuzClient(credentials).get_playlist(playlist_id)
        written, skipped = write_xspf(playlist, args.output)
    except (OSError, QobuzError, ValueError) as exc:
        print(f"Error: {exc}")
        return 1

    name = playlist.get("name") or playlist.get("title") or playlist_id
    print(f'Saved "{name}" with {written} tracks to {args.output}')
    if skipped:
        print(f"Skipped {skipped} tracks without a Qobuz ID.")
    return 0
