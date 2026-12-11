"""Library regression tests: no Discord token, audio decoder or network needed."""
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from music_library import FolderMusicLibrary, song_title


class MusicLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stations = {'a': {'name': 'Alpha', 'folder': 'alpha'},
                         'b': {'name': 'Beta', 'folder': 'beta'},
                         'missing': {'name': 'Missing', 'folder': 'missing'}}
        self.library = FolderMusicLibrary(self.root, self.stations)
        for folder, files in {'alpha': ['Seed.mp3', 'Seedling.FLAC', 'A Seed.ogg', 'notes.txt'],
                              'beta': ['Other.wav', 'Seed.m4a', 'Test.aac', 'Clip.opus']}.items():
            directory = self.root / folder
            directory.mkdir()
            for name in files:
                (directory / name).touch()
        (self.root / 'alpha' / 'nested.mp3').mkdir()
        (self.root / 'alpha' / 'nested.mp3' / 'Nested.mp3').touch()

    def test_scan_supported_files_only(self):
        self.assertEqual({Path(p).name for p in self.library.songs_in_station('a')},
                         {'Seed.mp3', 'Seedling.FLAC', 'A Seed.ogg'})
        self.assertEqual(len(self.library.songs_in_station('b')), 4)

    def test_missing_folder(self):
        self.assertEqual(self.library.songs_in_station('missing'), [])
        self.assertEqual(self.library.search_library('unknown'), [])

    def test_station_label_and_title(self):
        self.assertEqual(self.library.station_display_name('a'), 'Alpha')
        self.assertEqual(song_title(self.root / 'alpha' / 'Seed.mp3'), 'Seed')

    def test_search_exact_then_prefix_then_substring(self):
        matches = self.library.search_library(query='  SEED  ')
        self.assertEqual([(k, Path(p).name) for k, p in matches],
                         [('a', 'Seed.mp3'), ('b', 'Seed.m4a'),
                          ('a', 'Seedling.FLAC'), ('a', 'A Seed.ogg')])
        self.assertEqual(len(self.library.search_library('b', 'seed')), 1)
        self.assertEqual(len(self.library.search_library()), 7)

    def test_mix_preserves_track_membership(self):
        expected = self.library.songs_in_station('a') + self.library.songs_in_station('b')
        self.assertEqual(Counter(self.library.build_playlist(['a', 'b'])), Counter(expected))
        self.assertEqual(self.library.build_playlist([]), [])
        self.assertEqual(Counter(self.library.build_playlist(['a', 'a'])),
                         Counter(self.library.songs_in_station('a') * 2))

    def test_folder_refresh(self):
        (self.root / 'alpha' / 'New.mp3').touch()
        self.assertEqual(len(self.library.search_library('a', 'new')), 1)


if __name__ == '__main__':
    unittest.main()
