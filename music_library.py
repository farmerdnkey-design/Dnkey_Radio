"""Folder-backed music library, independent of Discord and the desktop UI.

Preserves v1.0.0 folder scanning, playlist and search behavior. A future
SQLite-backed library can provide this same interface.
"""
import random
from pathlib import Path

SUPPORTED_FORMATS = (
    ".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus"
)


def song_title(filepath):
    return Path(filepath).stem


class FolderMusicLibrary:
    def __init__(self, music_root, stations):
        self.music_root = Path(music_root)
        self.stations = stations

    def station_folder(self, station_key):
        return self.music_root / self.stations[station_key]["folder"]

    def songs_in_station(self, station_key):
        folder = self.station_folder(station_key)
        if not folder.exists():
            return []

        return [
            str(path)
            for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in SUPPORTED_FORMATS
        ]

    def build_playlist(self, station_keys):
        playlist = []
        for key in station_keys:
            playlist.extend(self.songs_in_station(key))
        random.shuffle(playlist)
        return playlist

    def station_display_name(self, station_key):
        return self.stations[station_key]["name"]

    def search_library(self, station=None, query=""):
        """Return (station key, path) pairs, with exact/prefix matches first."""
        query = query.strip().casefold()
        matches = []
        for key in ([station] if station else self.stations):
            if key not in self.stations:
                continue
            for path in self.songs_in_station(key):
                name = song_title(path).casefold()
                filename = Path(path).name.casefold()
                if query not in filename:
                    continue
                rank = 0 if query in (name, filename) else 1 if name.startswith(query) else 2
                matches.append((rank, name, key, path))
        matches.sort()
        return [(key, path) for _, _, key, path in matches]

