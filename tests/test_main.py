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
    LyricaServer,
    READ_LIBRARY_TRACKS_SCRIPT,
    READ_MISSING_TRACKS_SCRIPT,
    RECORD_SEPARATOR,
    WRITE_LYRICS_IF_EMPTY_SCRIPT,
    AppleScriptError,
    RateLimitError,
    Track,
    fetch_external_alternative,
    fetch_lrclib_lyrics,
    find_lrclib_alternatives,
    find_local_lyrics,
    main,
    normalized_key,
    parse_tracks,
    scan_library_tracks,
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

    def test_parses_all_library_tracks_and_unavailable_lyrics(self) -> None:
        rows = [
            ("1", "Song", "Artist", "Album", "240", "", "present", ""),
            ("2", "Other", "Artist", "Album", "", "", "unavailable", "Cannot read lyrics"),
        ]
        raw = RECORD_SEPARATOR.join(FIELD_SEPARATOR.join(row) for row in rows) + RECORD_SEPARATOR
        tracks = parse_tracks(raw, include_lyrics_state=True)
        self.assertEqual([track.lyrics_state for track in tracks], ["present", "unavailable"])
        self.assertEqual(tracks[1].lyrics_error, "Cannot read lyrics")
        self.assertIsNone(tracks[1].duration)
        bad = FIELD_SEPARATOR.join(("1", "Song", "Artist", "Album", "240", "", "other", ""))
        with self.assertRaisesRegex(AppleScriptError, "invalid lyrics status"):
            parse_tracks(bad, include_lyrics_state=True)

    def test_missing_duration_is_kept_as_unknown(self) -> None:
        raw = FIELD_SEPARATOR.join(("AB12", "Song", "Artist", "Album", "", "")) + RECORD_SEPARATOR
        self.assertEqual(parse_tracks(raw), [Track("AB12", "Song", "Artist", "Album", None)])

    def test_library_scan_rejects_missing_or_duplicate_ids(self) -> None:
        row = FIELD_SEPARATOR.join(("AB12", "Song", "Artist", "Album", "240", "", "missing", ""))
        for raw in (row + RECORD_SEPARATOR + row, FIELD_SEPARATOR.join(("", "Song", "Artist", "Album", "", "", "missing", ""))):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(AppleScriptError, "missing or duplicate track IDs"):
                    parse_tracks(raw, include_lyrics_state=True)

    @unittest.skipUnless(sys.platform == "darwin", "AppleScript requires macOS")
    def test_library_batch_rejects_incomplete_property_arrays(self) -> None:
        handler = READ_LIBRARY_TRACKS_SCRIPT.split("on checkLibraryBatch(", 1)[1].split("end checkLibraryBatch", 1)[0]
        script = (
            'on run\n'
            'my checkLibraryBatch(2, {{1, 2}, {"a", "b"}})\n'
            'try\n'
            'my checkLibraryBatch(2, {{1, 2}, {"a"}})\n'
            'on error errorMessage\n'
            'if errorMessage contains "incomplete library" then return "ok"\n'
            'error errorMessage\n'
            'end try\n'
            'error "incomplete batch was accepted"\n'
            'end run\n'
            'on checkLibraryBatch(' + handler + 'end checkLibraryBatch\n'
        )
        result = subprocess.run(
            ["/usr/bin/osascript", "-"], input=script, capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "ok")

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

    def test_scans_exclude_music_videos_and_digital_booklets(self) -> None:
        for library in (False, True):
            with self.subTest(library=library):
                base_rows = [
                    ("1", "Song", "Artist", "Album", "240", ""),
                    ("2", "Clip", "Artist", "Album", "240", ""),
                    ("3", "Digital Booklet - Album", "Artist", "Album", "", ""),
                    ("4", "Cover", "Artist", "Album", "", ""),
                    ("5", "Digital Booklet Cover", "Artist", "Album", "", ""),
                    ("6", "Video Games", "Artist", "Album", "200", ""),
                ]
                media = [("audio", "AAC audio file"), ("video", "MPEG-4 video file"),
                         ("audio", "PDF document"), ("audio", "PDF document"),
                         ("audio", "Unknown"), ("audio", "AAC audio file")]
                rows = [
                    base + (("missing", "") if library else ()) + metadata
                    for base, metadata in zip(base_rows, media)
                ]
                raw = RECORD_SEPARATOR.join(FIELD_SEPARATOR.join(row) for row in rows)
                with patch("main.run_applescript", return_value=raw):
                    tracks = scan_library_tracks() if library else scan_missing_tracks()
                self.assertEqual([track.persistent_id for track in tracks], ["1", "6"])

    def test_scan_rejects_invalid_media_metadata(self) -> None:
        row = FIELD_SEPARATOR.join(
            ("1", "Song", "Artist", "Album", "240", "", "missing", "", "invalid", "AAC")
        )
        with patch("main.run_applescript", return_value=row):
            with self.assertRaisesRegex(AppleScriptError, "invalid media type"):
                scan_library_tracks()

    def test_write_scope_can_be_explicitly_broadened(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", 240, "Album Artist")
        with patch("main.run_applescript", return_value="UPDATED") as run:
            set_lyrics_if_empty(track, "Example", target_artist="")
            self.assertEqual(run.call_args.args[2], "")
            self.assertEqual(run.call_args.args[-1], "Album Artist")

    @unittest.skipUnless(sys.platform == "darwin", "AppleScript requires macOS")
    def test_write_verification_accepts_music_line_endings(self) -> None:
        verification = WRITE_LYRICS_IF_EMPTY_SCRIPT.split(
            "        set lyrics of targetTrack to newLyrics\n", 1
        )[1].split("    end tell\n", 1)[0]
        verification = verification.replace("lyrics of targetTrack", "savedLyrics")
        script = (
            "on run argv\n"
            "set newLyrics to item 1 of argv\n"
            "set savedLyrics to item 2 of argv\n"
            + verification + "end run\n"
            + WRITE_LYRICS_IF_EMPTY_SCRIPT.split("end run\n", 1)[1]
        )
        for saved, expected in (
            ("First\rSecond", "UPDATED"),
            ("First\r\nSecond", "UPDATED"),
            ("First\nDifferent", "NOT_SAVED"),
            ("", "NOT_SAVED"),
        ):
            with self.subTest(saved=saved):
                result = subprocess.run(
                    ["/usr/bin/osascript", "-", "First\nSecond", saved],
                    input=script, capture_output=True, text=True, check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)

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

    def test_exact_instrumental_match_returns_marker(self) -> None:
        record = self.record | {"instrumental": True, "plainLyrics": None}
        with patch("main.urllib.request.urlopen", return_value=self.response(record)):
            self.assertEqual(fetch_lrclib_lyrics(self.track), ("instrumental", "instrumental"))
        with patch("main.urllib.request.urlopen", return_value=self.response(record | {"albumName": "Other"})):
            self.assertIsNone(fetch_lrclib_lyrics(self.track)[0])

    def test_missing_plain_lyrics_is_not_assumed_instrumental(self) -> None:
        with patch("main.urllib.request.urlopen", return_value=self.response(self.record | {"plainLyrics": None})):
            self.assertEqual(fetch_lrclib_lyrics(self.track), (None, "no plain lyrics available"))

    def test_cli_previews_and_applies_instrumental_marker(self) -> None:
        with patch("main.scan_missing_tracks", return_value=[self.track]), \
             patch("main.request_lrclib", return_value=self.record | {"instrumental": True}), \
             patch("main.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("main.configure_logging"), patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(main(["--lrclib"]), 0)
            self.assertIn("instrumental (LRCLIB)", stdout.getvalue())
            write.assert_not_called()
            self.assertEqual(main(["--lrclib", "--apply"]), 0)
            write.assert_called_once_with(self.track, "instrumental")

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

    def test_external_results_are_unverified_and_require_review(self) -> None:
        cases = [
            ("lyrics.ovh", {"lyrics": "Example"}, "lyrics.ovh"),
            ("Lyrica", {"status": "success", "data": {"source": "youtube_music", "lyrics": "Example"}}, "Lyrica / youtube_music"),
        ]
        for source, payload, expected_source in cases:
            with self.subTest(source=source), \
                 patch("main.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as request:
                results = fetch_external_alternative(self.track, source, 12345)
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0].lyrics, "Example")
                self.assertEqual(results[0].source, expected_source)
                self.assertIsNone(results[0].duration)
                self.assertEqual(results[0].album, "Unknown")
                url = request.call_args.args[0].full_url
                if source == "Lyrica":
                    self.assertIn("pass=true", url)
                    self.assertIn("fast=true", url)
                    self.assertNotIn("genius", url)
                else:
                    self.assertIn("/Artist/Song", url)

    def test_external_errors_do_not_become_matches(self) -> None:
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(
            b'{"status":"error","error":{"message":"No lyrics found"}}'
        )):
            self.assertEqual(fetch_external_alternative(self.track, "Lyrica", 12345), [])
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(
            b'{"status":"success","data":{"source":"genius","lyrics":"Example"}}'
        )):
            with self.assertRaisesRegex(RuntimeError, "unexpected provider"):
                fetch_external_alternative(self.track, "Lyrica", 12345)
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(b'{"lyrics":null}')):
            with self.assertRaisesRegex(RuntimeError, "invalid or empty"):
                fetch_external_alternative(self.track, "lyrics.ovh")
        error = urllib.error.HTTPError("https://example.invalid", 404, "Not Found", {}, None)
        with patch("main.urllib.request.urlopen", side_effect=error):
            self.assertEqual(fetch_external_alternative(self.track, "lyrics.ovh"), [])

    @unittest.skipUnless(
        (LyricaServer().home / ".venv/bin/python").is_file(), "Local Lyrica is not installed"
    )
    def test_installed_lyrica_dispatches_lrcmux_without_obsolete_filter(self) -> None:
        script = """
import asyncio
from unittest.mock import patch
from src.fetch_controller import _try_fetcher

class Response:
    status_code = 200
    def json(self):
        return {"lines": [{"text": "Synthetic example"}], "track": {}, "meta": {}}

class Client:
    def __init__(self, **kwargs): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def get(self, url, params):
        assert "sources" not in params, params
        return Response()

async def check():
    with patch("src.sources.lrcmux_fetcher.httpx.AsyncClient", Client):
        result = await _try_fetcher("lrcmux", "Example Artist", "Example Song", False)
        assert result and result["lyrics"] == "Synthetic example", result
asyncio.run(check())
"""
        home = LyricaServer().home
        result = subprocess.run(
            [str(home / ".venv/bin/python"), "-c", script],
            cwd=home, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
