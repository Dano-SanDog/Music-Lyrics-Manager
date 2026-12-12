from __future__ import annotations

import argparse
import json
import logging
import math
import re
import socket
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence


LOG_FILE = Path(__file__).with_name("music_lyrics.log")
TARGET_ARTIST = "Robin Trower"
FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"
INSTRUMENTAL_LYRICS = "instrumental"

TRACK_SCRIPT_HELPERS = r"""
on durationText(trackSeconds)
    if trackSeconds is missing value then return ""
    return (round trackSeconds) as text
end durationText

on safeField(fieldValue, fieldSeparator, recordSeparator)
    if fieldValue is missing value then return ""
    set valueText to fieldValue as text
    set valueText to my replaceText(valueText, fieldSeparator, " ")
    set valueText to my replaceText(valueText, recordSeparator, " ")
    set valueText to my replaceText(valueText, return, " ")
    set valueText to my replaceText(valueText, linefeed, " ")
    return valueText
end safeField

on mediaType(mediaKind)
    using terms from application "Music"
        if mediaKind is music video or mediaKind is movie or mediaKind is TV show then return "video"
    end using terms from
    return "audio"
end mediaType

on replaceText(sourceText, searchText, replacementText)
    set oldDelimiters to AppleScript's text item delimiters
    set AppleScript's text item delimiters to searchText
    set textPieces to text items of sourceText
    set AppleScript's text item delimiters to replacementText
    set resultText to textPieces as text
    set AppleScript's text item delimiters to oldDelimiters
    return resultText
end replaceText
"""

READ_MISSING_TRACKS_SCRIPT = r"""
on run argv
    set targetArtist to item 1 of argv
    set fieldSeparator to ASCII character 31
    set recordSeparator to ASCII character 30
    set outputText to ""

    tell application "Music"
        if targetArtist is "" then
            set libraryTracks to every file track of library playlist 1
        else
            set libraryTracks to every file track of library playlist 1 whose album artist is targetArtist
            set tracksWithoutAlbumArtist to every file track of library playlist 1 whose album artist is "" and artist is targetArtist
            set libraryTracks to libraryTracks & tracksWithoutAlbumArtist
        end if
        repeat with trackItem in libraryTracks
            set trackLyrics to lyrics of trackItem
            if trackLyrics is missing value then
                set hasNoLyrics to true
            else
                set hasNoLyrics to (trackLyrics is "")
            end if

            if hasNoLyrics then
                set trackId to persistent ID of trackItem as text
                set trackName to my safeField(name of trackItem, fieldSeparator, recordSeparator)
                set trackArtist to my safeField(artist of trackItem, fieldSeparator, recordSeparator)
                set trackAlbum to my safeField(album of trackItem, fieldSeparator, recordSeparator)
                set trackAlbumArtist to my safeField(album artist of trackItem, fieldSeparator, recordSeparator)
                set trackSeconds to duration of trackItem
                set trackDuration to my durationText(trackSeconds)
                set trackMedia to my mediaType(media kind of trackItem)
                set trackKind to my safeField(kind of trackItem, fieldSeparator, recordSeparator)
                set outputText to outputText & trackId & fieldSeparator & trackName & fieldSeparator & trackArtist & fieldSeparator & trackAlbum & fieldSeparator & trackDuration & fieldSeparator & trackAlbumArtist & fieldSeparator & trackMedia & fieldSeparator & trackKind & recordSeparator
            end if
        end repeat
    end tell

    return outputText
end run
""" + TRACK_SCRIPT_HELPERS

READ_LIBRARY_TRACKS_SCRIPT = r"""
on run argv
    set fieldSeparator to ASCII character 31
    set recordSeparator to ASCII character 30
    set outputRecords to {}

    tell application "Music"
        set expectedCount to count of tracks of library playlist 1
        set libraryTracks to every track of library playlist 1
        set trackIds to persistent ID of every track of library playlist 1
        set trackNames to name of every track of library playlist 1
        set trackArtists to artist of every track of library playlist 1
        set trackAlbums to album of every track of library playlist 1
        set trackAlbumArtists to album artist of every track of library playlist 1
        set trackDurations to duration of every track of library playlist 1
        set trackMediaKinds to media kind of every track of library playlist 1
        set trackKinds to kind of every track of library playlist 1
        my checkLibraryBatch(expectedCount, {libraryTracks, trackIds, trackNames, trackArtists, trackAlbums, trackAlbumArtists, trackDurations, trackMediaKinds, trackKinds})

        repeat with trackIndex from 1 to expectedCount
            set trackItem to item trackIndex of libraryTracks
            set trackId to item trackIndex of trackIds
            set lyricsState to "unavailable"
            set lyricsError to ""
            set readableId to false
            try
                set actualId to persistent ID of trackItem
                set readableId to true
            on error errorMessage number errorNumber
                set lyricsError to my safeField((errorNumber as text) & ": " & errorMessage, fieldSeparator, recordSeparator)
            end try
            if readableId then
                if actualId is not trackId then error "Music's library changed during loading. Please load it again."
                try
                    set trackLyrics to lyrics of trackItem
                    if trackLyrics is missing value or trackLyrics is "" then
                        set lyricsState to "missing"
                    else
                        set lyricsState to "present"
                    end if
                on error errorMessage number errorNumber
                    set lyricsError to my safeField((errorNumber as text) & ": " & errorMessage, fieldSeparator, recordSeparator)
                end try
            end if
            set trackName to my safeField(item trackIndex of trackNames, fieldSeparator, recordSeparator)
            set trackArtist to my safeField(item trackIndex of trackArtists, fieldSeparator, recordSeparator)
            set trackAlbum to my safeField(item trackIndex of trackAlbums, fieldSeparator, recordSeparator)
            set trackAlbumArtist to my safeField(item trackIndex of trackAlbumArtists, fieldSeparator, recordSeparator)
            set trackDuration to my durationText(item trackIndex of trackDurations)
            set trackMedia to my mediaType(item trackIndex of trackMediaKinds)
            set trackKind to my safeField(item trackIndex of trackKinds, fieldSeparator, recordSeparator)
            set end of outputRecords to (my safeField(trackId, fieldSeparator, recordSeparator)) & fieldSeparator & trackName & fieldSeparator & trackArtist & fieldSeparator & trackAlbum & fieldSeparator & trackDuration & fieldSeparator & trackAlbumArtist & fieldSeparator & lyricsState & fieldSeparator & lyricsError & fieldSeparator & trackMedia & fieldSeparator & trackKind
        end repeat
        if (count of tracks of library playlist 1) is not expectedCount or (persistent ID of every track of library playlist 1) is not trackIds then error "Music's library changed during loading. Please load it again."
    end tell
    set AppleScript's text item delimiters to recordSeparator
    return outputRecords as text
end run

on checkLibraryBatch(expectedCount, batches)
    repeat with batch in batches
        if (count of batch) is not expectedCount then error "Music returned an incomplete library. Please load it again."
    end repeat
end checkLibraryBatch
""" + TRACK_SCRIPT_HELPERS

WRITE_LYRICS_IF_EMPTY_SCRIPT = r"""
on run argv
    set targetId to item 1 of argv
    set targetArtist to item 2 of argv
    set newLyrics to item 3 of argv
    set expectedTitle to item 4 of argv
    set expectedArtist to item 5 of argv
    set expectedAlbum to item 6 of argv
    set expectedDuration to item 7 of argv as integer
    set expectedAlbumArtist to item 8 of argv

    tell application "Music"
        set matchingTracks to every track of library playlist 1 whose persistent ID is targetId
        if (count of matchingTracks) is 0 then return "NOT_FOUND"
        if (count of matchingTracks) is not 1 then return "AMBIGUOUS"

        set targetTrack to item 1 of matchingTracks
        set albumArtist to album artist of targetTrack
        if albumArtist is missing value then set albumArtist to ""
        if albumArtist is not expectedAlbumArtist then return "CHANGED"
        if targetArtist is not "" then
            if albumArtist is "" then set albumArtist to artist of targetTrack as text
            if albumArtist is not targetArtist then return "OUT_OF_SCOPE"
        end if
        set trackSeconds to duration of targetTrack
        if trackSeconds is missing value then return "CHANGED"
        set trackDuration to round trackSeconds
        if name of targetTrack is not expectedTitle or artist of targetTrack is not expectedArtist or album of targetTrack is not expectedAlbum or trackDuration is not expectedDuration then return "CHANGED"

        set currentLyrics to lyrics of targetTrack
        if currentLyrics is not missing value and currentLyrics is not "" then return "SKIPPED"

        set lyrics of targetTrack to newLyrics
        set savedLyrics to lyrics of targetTrack
        if savedLyrics is missing value then return "NOT_SAVED"
        if (my normalizedLyrics(savedLyrics)) is not (my normalizedLyrics(newLyrics)) then return "NOT_SAVED"
        return "UPDATED"
    end tell
end run

on normalizedLyrics(lyricText)
    set normalizedText to my replaceText(lyricText, return & linefeed, return)
    return my replaceText(normalizedText, linefeed, return)
end normalizedLyrics
""" + TRACK_SCRIPT_HELPERS

INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class AppleScriptError(RuntimeError):
    pass


class LyricsServiceError(RuntimeError):
    pass


class RateLimitError(LyricsServiceError):
    pass


@dataclass(frozen=True)
class Track:
    persistent_id: str
    title: str
    artist: str
    album: str
    duration: int | None
    album_artist: str = ""
    lyrics_state: Literal["missing", "present", "unavailable"] = "missing"
    lyrics_error: str = ""

    @property
    def lyrics_stem(self) -> str:
        artist = safe_filename_component(self.artist)
        title = safe_filename_component(self.title)
        return f"{artist} - {title}"


@dataclass(frozen=True)
class LocalMatch:
    track: Track
    lyrics_file: Path | None
    reason: str | None


@dataclass(frozen=True)
class Alternative:
    record_id: int | None
    title: str
    artist: str
    album: str
    duration: float | None
    lyrics: str
    source: str = "LRCLIB"


def safe_filename_component(value: str) -> str:
    return INVALID_FILENAME_CHARS.sub("_", value).strip().rstrip(".")


def parse_tracks(
    output: str, include_lyrics_state: bool = False, include_media_metadata: bool = False
) -> list[Track]:
    tracks: list[Track] = []
    seen_ids: set[str] = set()
    for record in output.rstrip("\n").split(RECORD_SEPARATOR):
        if not record:
            continue
        fields = record.split(FIELD_SEPARATOR)
        expected_fields = (8 if include_lyrics_state else 6) + (2 if include_media_metadata else 0)
        if len(fields) != expected_fields:
            raise AppleScriptError("Music returned track data in an unexpected format.")
        if include_lyrics_state:
            if not fields[0] or fields[0] in seen_ids:
                raise AppleScriptError("Music returned missing or duplicate track IDs. Please load the library again.")
            seen_ids.add(fields[0])
        try:
            track_duration = int(fields[4]) if fields[4] else None
        except ValueError as error:
            raise AppleScriptError("Music returned an invalid track duration.") from error
        if include_media_metadata:
            media_type, file_kind = fields[-2:]
            if media_type not in ("audio", "video"):
                raise AppleScriptError("Music returned an invalid media type.")
            if (
                media_type == "video"
                or re.search(r"\b(?:video|pdf)\b", file_kind, re.IGNORECASE)
                or re.match(r"\s*digital\s+booklet\b", fields[1], re.IGNORECASE)
            ):
                continue
        if include_lyrics_state:
            state = fields[6]
            if state not in ("missing", "present", "unavailable"):
                raise AppleScriptError("Music returned an invalid lyrics status.")
            if state == "unavailable" and not fields[7]:
                raise AppleScriptError("Music did not explain an unavailable lyrics status.")
            tracks.append(Track(fields[0], fields[1], fields[2], fields[3], track_duration, fields[5], state, fields[7]))
        else:
            tracks.append(Track(fields[0], fields[1], fields[2], fields[3], track_duration, fields[5]))
    return tracks


def run_applescript(script: str, *arguments: str) -> str:
    if sys.platform != "darwin":
        raise AppleScriptError("This tool can only control Apple Music on macOS.")

    result = subprocess.run(
        ["/usr/bin/osascript", "-s", "h", "-", *arguments],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        details = result.stderr.strip() or "AppleScript failed without an error message."
        raise AppleScriptError(details)
    return result.stdout.rstrip("\n")


def scan_missing_tracks(target_artist: str = TARGET_ARTIST) -> list[Track]:
    return parse_tracks(
        run_applescript(READ_MISSING_TRACKS_SCRIPT, target_artist), include_media_metadata=True
    )


def scan_library_tracks() -> list[Track]:
    tracks = parse_tracks(
        run_applescript(READ_LIBRARY_TRACKS_SCRIPT),
        include_lyrics_state=True, include_media_metadata=True,
    )
    for track in tracks:
        if track.lyrics_state == "unavailable":
            logging.warning("Could not read lyrics for %s - %s: %s", track.artist, track.title, track.lyrics_error)
    return tracks


def find_local_lyrics(tracks: Sequence[Track], lyrics_directory: Path) -> list[LocalMatch]:
    if not lyrics_directory.is_dir():
        raise FileNotFoundError(f"Lyrics folder not found: {lyrics_directory}")

    local_files: dict[str, list[Path]] = defaultdict(list)
    for path in lyrics_directory.iterdir():
        if path.is_file() and path.suffix.casefold() == ".txt":
            local_files[normalized_key(path.stem)].append(path)

    track_counts = Counter(normalized_key(track.lyrics_stem) for track in tracks)
    matches: list[LocalMatch] = []
    for track in tracks:
        key = normalized_key(track.lyrics_stem)
        if track.duration is None:
            matches.append(LocalMatch(track, None, "missing duration in Music"))
        elif track_counts[key] > 1:
            matches.append(LocalMatch(track, None, "more than one library track has this artist and title"))
        elif len(local_files[key]) > 1:
            matches.append(LocalMatch(track, None, "more than one local lyrics file has this name"))
        elif not local_files[key]:
            matches.append(LocalMatch(track, None, "no matching .txt file"))
        else:
            matches.append(LocalMatch(track, local_files[key][0], None))
    return matches


def normalized_key(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def simplified_title(title: str) -> str:
    previous = None
    while title != previous:
        previous = title
        title = re.sub(r"\([^()]*\)", " ", title)
    title = re.sub(
        r"\s*[-–—:]\s*(?:live|long|extended|alternate|alternative)\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(
        r"\s+live\s+(?:at|from|in)\b.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(
        r"\s+(?:live|long|extended|alternate|alternative)(?:\s+version)?\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    return " ".join(title.split()).strip(" -–—:")


def request_lrclib(endpoint: str, params: dict[str, str | int]) -> object:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"https://lrclib.net/api/{endpoint}?{query}",
        headers={"User-Agent": "MusicLyricsManager/0.1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404 and endpoint == "get":
            return None
        if error.code in {429, 503}:
            retry_after = error.headers.get("Retry-After")
            delay = f"{retry_after} seconds or more" if retry_after else "a while"
            reason = "rate limit reached" if error.code == 429 else "is unavailable"
            raise RateLimitError(f"LRCLIB {reason}; wait {delay} before retrying.") from error
        raise LyricsServiceError(f"LRCLIB returned HTTP {error.code}.") from error
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise LyricsServiceError(f"Could not retrieve LRCLIB data: {error}") from error


def fetch_lrclib_lyrics(track: Track) -> tuple[str | None, str]:
    if not track.title.strip() or not track.artist.strip() or not track.album.strip():
        return None, "missing title, artist, or album metadata"
    if track.duration is None:
        return None, "missing duration in Music"
    if not 1 <= track.duration <= 3600:
        return None, "duration is outside LRCLIB's supported range"

    record = request_lrclib("get", {
        "track_name": track.title,
        "artist_name": track.artist,
        "album_name": track.album,
        "duration": track.duration,
    })
    if record is None:
        return None, "no LRCLIB match"
    if not isinstance(record, dict):
        raise LyricsServiceError("LRCLIB returned an invalid response.")
    for key, expected in (("trackName", track.title), ("artistName", track.artist), ("albumName", track.album)):
        actual = record.get(key)
        if not isinstance(actual, str) or normalized_key(actual.strip()) != normalized_key(expected.strip()):
            return None, f"LRCLIB {key} does not match"
    duration = record.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or abs(duration - track.duration) > 2:
        return None, "LRCLIB duration does not match"
    if record.get("instrumental") is True:
        return INSTRUMENTAL_LYRICS, "instrumental"
    if record.get("instrumental") is not False:
        raise LyricsServiceError("LRCLIB returned an invalid instrumental flag.")
    lyrics = record.get("plainLyrics")
    if not isinstance(lyrics, str) or not lyrics.strip():
        return None, "no plain lyrics available"
    if "\x00" in lyrics:
        raise LyricsServiceError("LRCLIB returned lyrics containing an invalid null character.")
    return lyrics, "matched"


def find_lrclib_alternatives(track: Track) -> list[Alternative]:
    title = simplified_title(track.title)
    if not title or not track.artist.strip():
        raise LyricsServiceError("Cannot search without a usable song title and artist.")
    if track.duration is None or not 1 <= track.duration <= 3600:
        raise LyricsServiceError("Cannot safely apply lyrics without a valid duration in Music.")
    records = request_lrclib("search", {"track_name": title, "artist_name": track.artist})
    if not isinstance(records, list):
        raise LyricsServiceError("LRCLIB returned an invalid search response.")

    alternatives: list[Alternative] = []
    for record in records:
        if not isinstance(record, dict):
            raise LyricsServiceError("LRCLIB returned an invalid search result.")
        record_id = record.get("id")
        name = record.get("trackName")
        artist = record.get("artistName")
        album = record.get("albumName")
        duration = record.get("duration")
        lyrics = record.get("plainLyrics")
        if (
            isinstance(record_id, bool) or not isinstance(record_id, int)
            or not isinstance(name, str) or not isinstance(artist, str) or not isinstance(album, str)
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0
        ):
            raise LyricsServiceError("LRCLIB returned a search result with invalid metadata.")
        if (
            normalized_key(simplified_title(name)) != normalized_key(title)
            or normalized_key(artist.strip()) != normalized_key(track.artist.strip())
            or record.get("instrumental") is not False
            or not isinstance(lyrics, str) or not lyrics.strip() or "\x00" in lyrics
        ):
            continue
        alternatives.append(Alternative(record_id, name, artist, album, float(duration), lyrics))
    return alternatives


def fetch_external_alternative(track: Track, source: str, lyrica_port: int | None = None) -> list[Alternative]:
    title = simplified_title(track.title)
    if not title or not track.artist.strip():
        raise LyricsServiceError("Cannot search without a usable song title and artist.")
    if track.duration is None or not 1 <= track.duration <= 3600:
        raise LyricsServiceError("Cannot safely apply lyrics without a valid duration in Music.")
    if source == "lyrics.ovh":
        artist_path = urllib.parse.quote(track.artist.strip(), safe="")
        title_path = urllib.parse.quote(title, safe="")
        url = f"https://api.lyrics.ovh/v1/{artist_path}/{title_path}"
    elif source == "Lyrica" and lyrica_port is not None:
        params = urllib.parse.urlencode({
            "artist": track.artist.strip(), "song": title,
            "sequence": "lrcmux,youtube,netease,megalobiz", "pass": "true",
            "fast": "true",
        })
        url = f"http://127.0.0.1:{lyrica_port}/lyrics/?{params}"
    else:
        raise LyricsServiceError(f"Unknown or unavailable source: {source}.")

    request = urllib.request.Request(url, headers={"User-Agent": "MusicLyricsManager/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=70 if source == "Lyrica" else 60) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404 and source == "lyrics.ovh":
            return []
        if error.code == 429:
            raise RateLimitError(f"{source} rate limit reached. Wait before retrying.") from error
        raise LyricsServiceError(f"{source} returned HTTP {error.code}.") from error
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise LyricsServiceError(f"Could not retrieve {source} data: {error}") from error

    if not isinstance(data, dict):
        raise LyricsServiceError(f"{source} returned an invalid response.")
    label = source
    if source == "Lyrica":
        if data.get("status") == "error" and isinstance(data.get("error"), dict):
            message = data["error"].get("message")
            if message == "No lyrics found":
                return []
            raise LyricsServiceError(f"Lyrica search failed: {message or 'unknown error'}.")
        if data.get("status") != "success" or not isinstance(data.get("data"), dict):
            raise LyricsServiceError("Lyrica returned an invalid response.")
        data = data["data"]
        provider = data.get("source")
        if provider not in {"lrcmux", "youtube_music", "netease", "megalobiz"}:
            raise LyricsServiceError("Lyrica returned an unexpected provider.")
        label = f"Lyrica / {provider}"
    lyrics = data.get("lyrics")
    if not isinstance(lyrics, str) or not lyrics.strip() or "\x00" in lyrics:
        raise LyricsServiceError(f"{source} returned invalid or empty lyrics.")
    return [Alternative(None, title, track.artist, "Unknown", None, lyrics, label)]


class LyricaServer:
    def __init__(self) -> None:
        self.home = Path.home() / "Library/Application Support/Music Lyrics Manager/Lyrica"
        self.process: subprocess.Popen | None = None
        self.port: int | None = None

    def start(self) -> int:
        if self.process is not None and self.process.poll() is None and self.port is not None:
            return self.port
        python = self.home / ".venv/bin/python"
        if not python.is_file():
            raise LyricsServiceError("Lyrica is not installed. See the README for setup.")
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
        except OSError as error:
            raise LyricsServiceError(f"Could not allocate a local port for Lyrica: {error}") from error
        log_path = self.home / "music-lyrics-manager.log"
        try:
            with log_path.open("a", encoding="utf-8") as log:
                self.process = subprocess.Popen(
                    [str(python), "-m", "flask", "--app", "src.app:app", "run",
                     "--host", "127.0.0.1", "--port", str(port), "--no-reload"],
                    cwd=self.home, stdout=log, stderr=subprocess.STDOUT,
                )
        except OSError as error:
            raise LyricsServiceError(f"Could not start Lyrica: {error}") from error
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise LyricsServiceError(f"Lyrica stopped during startup. Check {log_path}.")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
                    health = json.load(response)
                if isinstance(health, dict) and health.get("service") == "Lyrica":
                    self.port = port
                    return port
                self.stop()
                raise LyricsServiceError("Unexpected service on Lyrica's local port.")
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(0.2)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                self.stop()
                raise LyricsServiceError("Lyrica returned an invalid health response.") from error
        self.stop()
        raise LyricsServiceError(f"Lyrica did not start in time. Check {log_path}.")

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
        self.port = None


def set_lyrics_if_empty(track: Track, lyrics: str, target_artist: str = TARGET_ARTIST) -> str:
    if track.duration is None:
        raise AppleScriptError("Cannot update a track without a known duration.")
    result = run_applescript(
        WRITE_LYRICS_IF_EMPTY_SCRIPT,
        track.persistent_id,
        target_artist,
        lyrics,
        track.title,
        track.artist,
        track.album,
        str(track.duration),
        track.album_artist,
    )
    if result not in {"UPDATED", "SKIPPED", "NOT_FOUND", "AMBIGUOUS", "OUT_OF_SCOPE", "CHANGED", "NOT_SAVED"}:
        raise AppleScriptError(f"Music returned an unexpected update result: {result!r}")
    return result


def configure_logging() -> None:
    logging.basicConfig(
        filename=LOG_FILE,
        encoding="utf-8",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def print_track(track: Track) -> None:
    album = f" ({track.album})" if track.album else ""
    print(f"{track.artist} - {track.title}{album}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Preview missing Apple Music lyrics or add matching local text files."
    )
    parser.add_argument(
        "--lyrics-dir",
        type=Path,
        help="folder containing UTF-8 .txt files named 'Artist - Title.txt'",
    )
    parser.add_argument(
        "--lrclib",
        action="store_true",
        help="look up lyrics online, sending track title, artist, album and duration to LRCLIB",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write matching lyrics to Apple Music; without this, only preview",
    )
    args = parser.parse_args(argv)
    if args.lrclib and args.lyrics_dir is not None:
        parser.error("Choose either --lrclib or --lyrics-dir, not both.")
    if args.apply and not args.lrclib and args.lyrics_dir is None:
        parser.error("--apply requires --lrclib or --lyrics-dir.")

    configure_logging()
    try:
        tracks = scan_missing_tracks()
    except AppleScriptError as error:
        logging.error("Could not scan Apple Music: %s", error)
        print(f"Could not scan Apple Music: {error}", file=sys.stderr)
        return 1

    tracks.sort(key=lambda track: (track.artist.casefold(), track.title.casefold()))
    print(f"Found {len(tracks)} track(s) with no lyrics.")
    for track in tracks:
        print_track(track)
        logging.info("Missing lyrics: %s - %s", track.artist, track.title)

    if args.lyrics_dir is None and not args.lrclib:
        print("\nTo search LRCLIB, add --lrclib; for local files, add --lyrics-dir PATH.")
        return 0

    if args.lrclib:
        failures = 0
        for index, track in enumerate(tracks):
            if index:
                time.sleep(0.5)
            try:
                lyrics, reason = fetch_lrclib_lyrics(track)
                if lyrics is None:
                    print(f"SKIP: {track.artist} - {track.title}: {reason}")
                    logging.info("Skipped %s - %s: %s", track.artist, track.title, reason)
                    continue
                if not args.apply:
                    match_type = "instrumental (LRCLIB)" if reason == "instrumental" else "LRCLIB match"
                    print(f"PREVIEW: {match_type} for {track.artist} - {track.title} ({track.album})")
                    logging.info("Previewed %s: %s - %s (%s)", match_type, track.artist, track.title, track.album)
                    continue
                result = set_lyrics_if_empty(track, lyrics)
                print(f"{result}: {track.artist} - {track.title}")
                logging.info("%s: %s - %s", result, track.artist, track.title)
            except RateLimitError as error:
                print(f"ERROR: {error} Remaining tracks were not processed.", file=sys.stderr)
                logging.error("LRCLIB rate limit: %s; remaining tracks not processed", error)
                return 1
            except (LyricsServiceError, AppleScriptError, OSError) as error:
                failures += 1
                print(f"ERROR: {track.artist} - {track.title}: {error}", file=sys.stderr)
                logging.error("Could not process %s - %s: %s", track.artist, track.title, error)
        return 1 if failures else 0

    try:
        matches = find_local_lyrics(tracks, args.lyrics_dir)
    except OSError as error:
        logging.error("Could not read lyrics folder: %s", error)
        print(f"Could not read lyrics folder: {error}", file=sys.stderr)
        return 1

    failures = 0
    for match in matches:
        track = match.track
        if match.reason is not None:
            print(f"SKIP: {track.artist} - {track.title}: {match.reason}")
            logging.info("Skipped %s - %s: %s", track.artist, track.title, match.reason)
            continue

        assert match.lyrics_file is not None
        if not args.apply:
            print(f"PREVIEW: would add {match.lyrics_file.name} to {track.artist} - {track.title}")
            logging.info("Previewed %s for %s - %s", match.lyrics_file.name, track.artist, track.title)
            continue

        try:
            lyrics = match.lyrics_file.read_text(encoding="utf-8-sig")
            if not lyrics.strip():
                print(f"SKIP: {match.lyrics_file.name} is empty.")
                logging.info("Skipped empty lyrics file %s", match.lyrics_file)
                continue
            result = set_lyrics_if_empty(track, lyrics)
        except (AppleScriptError, OSError, UnicodeError) as error:
            failures += 1
            print(f"ERROR: {track.artist} - {track.title}: {error}", file=sys.stderr)
            logging.error("Could not update %s - %s: %s", track.artist, track.title, error)
            continue

        print(f"{result}: {track.artist} - {track.title}")
        logging.info("%s: %s - %s", result, track.artist, track.title)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
