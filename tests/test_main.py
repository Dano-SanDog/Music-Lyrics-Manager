import tempfile
import unittest
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch

from main import (
    FIELD_SEPARATOR,
    READ_MISSING_TRACKS_SCRIPT,
    RECORD_SEPARATOR,
    AppleScriptError,
    RateLimitError,
    Track,
    fetch_lrclib_lyrics,
    find_lrclib_alternatives,
    find_local_lyrics,
    main,
    normalized_key,
    parse_tracks,
    scan_missing_tracks,
    safe_filename_component,
    set_lyrics_if_empty,
    simplified_title,
)


class ParseTracksTests(unittest.TestCase):
    def test_parses_track_fields(self) -> None:
        raw = FIELD_SEPARATOR.join(("AB12", "Song", "Artist", "Album", "240", "Album Artist")) + RECORD_SEPARATOR
        self.assertEqual(parse_tracks(raw), [Track("AB12", "Song", "Artist", "Album", 240, "Album Artist")])

    def test_rejects_malformed_track_data(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "unexpected format"):
            parse_tracks("AB12\x1fSong")

    def test_missing_duration_is_kept_as_unknown(self) -> None:
        raw = FIELD_SEPARATOR.join(("AB12", "Song", "Artist", "Album", "", "")) + RECORD_SEPARATOR
        self.assertEqual(parse_tracks(raw), [Track("AB12", "Song", "Artist", "Album", None)])

    @unittest.skipUnless(sys.platform == "darwin", "AppleScript requires macOS")
    def test_duration_handler_accepts_missing_and_numeric_values(self) -> None:
        handler = READ_MISSING_TRACKS_SCRIPT.split("on durationText(", 1)[1].split("on safeField(", 1)[0]
        script = (
            'on run\n'
            'if my durationText(missing value) is not "" then error "missing duration was not empty"\n'
            'if my durationText(235.2) is not "235" then error "numeric duration was incorrect"\n'
            'return "ok"\n'
            'end run\n'
            'on durationText(' + handler
        )
        result = subprocess.run(
            ["/usr/bin/osascript", "-"], input=script, capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "ok")

    def test_default_scan_keeps_robin_trower_scope(self) -> None:
        with patch("main.run_applescript", return_value="") as run:
            self.assertEqual(scan_missing_tracks(), [])
            self.assertEqual(run.call_args.args[1], "Robin Trower")

    def test_write_scope_can_be_explicitly_broadened(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", 240, "Album Artist")
        with patch("main.run_applescript", return_value="UPDATED") as run:
            set_lyrics_if_empty(track, "Example", target_artist="")
            self.assertEqual(run.call_args.args[2], "")
            self.assertEqual(run.call_args.args[-1], "Album Artist")

    def test_missing_duration_never_writes(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", None)
        with patch("main.run_applescript") as run:
            with self.assertRaisesRegex(AppleScriptError, "known duration"):
                set_lyrics_if_empty(track, "Example", target_artist="")
            run.assert_not_called()


class LocalLyricsTests(unittest.TestCase):
    def test_matches_case_insensitive_artist_title_filename(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", 240)
        with tempfile.TemporaryDirectory() as directory:
            lyrics_file = Path(directory) / "artist - song.txt"
            lyrics_file.write_text("Authorized lyrics", encoding="utf-8")

            matches = find_local_lyrics([track], Path(directory))

        self.assertEqual(matches[0].lyrics_file, lyrics_file)
        self.assertIsNone(matches[0].reason)

    def test_skips_ambiguous_library_tracks(self) -> None:
        first = Track("AB12", "Song", "Artist", "Album One", 240)
        second = Track("CD34", "Song", "Artist", "Album Two", 240)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "Artist - Song.txt").write_text("Lyrics", encoding="utf-8")
            matches = find_local_lyrics([first, second], Path(directory))

        self.assertTrue(all(match.lyrics_file is None for match in matches))
        self.assertTrue(all("more than one library track" in (match.reason or "") for match in matches))

    def test_replaces_filename_path_separators(self) -> None:
        self.assertEqual(safe_filename_component("A/B:C"), "A_B_C")

    def test_normalizes_unicode_for_filename_matching(self) -> None:
        self.assertEqual(normalized_key("caf\u00e9"), normalized_key("cafe\u0301"))

    def test_local_preview_skips_track_without_duration(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", None)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "Artist - Song.txt").write_text("Example", encoding="utf-8")
            matches = find_local_lyrics([track], Path(directory))
        self.assertIsNone(matches[0].lyrics_file)
        self.assertEqual(matches[0].reason, "missing duration in Music")


class LrclibTests(unittest.TestCase):
    def setUp(self) -> None:
        self.track = Track("AB12", "Song", "Artist", "Album", 240)
        self.record = {
            "trackName": "Song",
            "artistName": "Artist",
            "albumName": "Album",
            "duration": 241,
            "instrumental": False,
            "plainLyrics": "Sample text",
        }

    def response(self, record: dict) -> io.BytesIO:
        return io.BytesIO(json.dumps(record).encode())

    def test_exact_metadata_and_duration_matches(self) -> None:
        with patch("main.urllib.request.urlopen", return_value=self.response(self.record)):
            self.assertEqual(fetch_lrclib_lyrics(self.track), ("Sample text", "matched"))

    def test_rejects_mismatched_metadata_and_duration(self) -> None:
        for field, value in (("albumName", "Other"), ("duration", 243)):
            with self.subTest(field=field):
                record = self.record | {field: value}
                with patch("main.urllib.request.urlopen", return_value=self.response(record)):
                    lyrics, reason = fetch_lrclib_lyrics(self.track)
                    self.assertIsNone(lyrics)
                    self.assertIn("does not match", reason)

    def test_skips_instrumental_and_missing_plain_lyrics(self) -> None:
        for changes in ({"instrumental": True}, {"plainLyrics": None}):
            with self.subTest(changes=changes):
                with patch("main.urllib.request.urlopen", return_value=self.response(self.record | changes)):
                    self.assertIsNone(fetch_lrclib_lyrics(self.track)[0])

    def test_rate_limit_stops_lookup(self) -> None:
        error = urllib.error.HTTPError("https://lrclib.net", 429, "Too Many Requests", {"Retry-After": "30"}, None)
        with patch("main.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(RateLimitError, "30"):
                fetch_lrclib_lyrics(self.track)

    def test_not_found_is_skipped(self) -> None:
        error = urllib.error.HTTPError("https://lrclib.net", 404, "Not Found", {}, None)
        with patch("main.urllib.request.urlopen", side_effect=error):
            self.assertEqual(fetch_lrclib_lyrics(self.track), (None, "no LRCLIB match"))

    def test_missing_duration_skips_lookup(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", None)
        with patch("main.urllib.request.urlopen") as request:
            self.assertEqual(fetch_lrclib_lyrics(track), (None, "missing duration in Music"))
            request.assert_not_called()

    def test_batch_stops_after_rate_limit(self) -> None:
        other_track = Track("CD34", "Other Song", "Artist", "Album", 240)
        with patch("main.scan_missing_tracks", return_value=[self.track, other_track]), \
             patch("main.fetch_lrclib_lyrics", side_effect=RateLimitError("wait 30 seconds")) as fetch, \
             patch("main.set_lyrics_if_empty") as write, \
             patch("main.configure_logging"):
            self.assertEqual(main(["--lrclib", "--apply"]), 1)
            self.assertEqual(fetch.call_count, 1)
            write.assert_not_called()

    def test_preview_does_not_write_and_apply_does(self) -> None:
        with patch("main.scan_missing_tracks", return_value=[self.track]), \
             patch("main.fetch_lrclib_lyrics", return_value=("Sample text", "matched")), \
             patch("main.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("main.configure_logging"):
            self.assertEqual(main(["--lrclib"]), 0)
            write.assert_not_called()
            self.assertEqual(main(["--lrclib", "--apply"]), 0)
            write.assert_called_once_with(self.track, "Sample text")

    def test_scan_only_does_not_contact_lrclib(self) -> None:
        with patch("main.scan_missing_tracks", return_value=[self.track]), \
             patch("main.fetch_lrclib_lyrics") as fetch, \
             patch("main.configure_logging"):
            self.assertEqual(main([]), 0)
            fetch.assert_not_called()


class AlternativeSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.track = Track("AB12", "Song (Live at Hall) - Long Version", "Artist", "Live Album", 310)
        self.record = {
            "id": 42, "trackName": "Song", "artistName": "Artist",
            "albumName": "Studio Album", "duration": 240,
            "instrumental": False, "plainLyrics": "Example text",
        }

    def test_simplifies_version_suffixes_without_removing_internal_words(self) -> None:
        self.assertEqual(simplified_title(self.track.title), "Song")
        self.assertEqual(simplified_title("Song - Alternative Version"), "Song")
        self.assertEqual(simplified_title("Song Live at the Hall"), "Song")
        self.assertEqual(simplified_title("Live and Let Die"), "Live and Let Die")
        self.assertEqual(simplified_title("Song (Remastered (2020))"), "Song")

    def test_search_only_returns_same_artist_and_base_title_with_plain_lyrics(self) -> None:
        records = [
            self.record,
            self.record | {"id": 43, "artistName": "Different Artist"},
            self.record | {"id": 44, "trackName": "Another Song"},
            self.record | {"id": 45, "instrumental": True},
            self.record | {"id": 46, "plainLyrics": None},
        ]
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(records).encode())) as request:
            results = find_lrclib_alternatives(self.track)
        self.assertEqual([item.record_id for item in results], [42])
        self.assertEqual(results[0].album, "Studio Album")
        self.assertEqual(results[0].duration, 240)
        self.assertIn("track_name=Song", request.call_args.args[0].full_url)

    def test_invalid_or_missing_duration_does_not_search(self) -> None:
        track = Track("AB12", "Song (Live)", "Artist", "Album", None)
        with patch("main.urllib.request.urlopen") as request:
            with self.assertRaisesRegex(RuntimeError, "valid duration"):
                find_lrclib_alternatives(track)
            request.assert_not_called()

    def test_malformed_response_is_reported(self) -> None:
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(b"{}")):
            with self.assertRaisesRegex(RuntimeError, "invalid search response"):
                find_lrclib_alternatives(self.track)


if __name__ == "__main__":
    unittest.main()
