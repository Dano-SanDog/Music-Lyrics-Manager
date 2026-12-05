from __future__ import annotations

import argparse
import json
import logging
import math
import re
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
from typing import Sequence


LOG_FILE = Path(__file__).with_name("music_lyrics.log")
TARGET_ARTIST = "Robin Trower"
FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"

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
                set outputText to outputText & trackId & fieldSeparator & trackName & fieldSeparator & trackArtist & fieldSeparator & trackAlbum & fieldSeparator & trackDuration & fieldSeparator & trackAlbumArtist & recordSeparator
            end if
        end repeat
    end tell

    return outputText
end run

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
        set matchingTracks to every file track of library playlist 1 whose persistent ID is targetId
        if (count of matchingTracks) is 0 then return "NOT_FOUND"
        if (count of matchingTracks) is not 1 then return "AMBIGUOUS"

        set targetTrack to item 1 of matchingTracks
        set albumArtist to album artist of targetTrack as text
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
        return "UPDATED"
    end tell
end run
"""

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
    record_id: int
    title: str
    artist: str
    album: str
    duration: float
    lyrics: str


def safe_filename_component(value: str) -> str:
    return INVALID_FILENAME_CHARS.sub("_", value).strip().rstrip(".")


def parse_tracks(output: str) -> list[Track]:
    tracks: list[Track] = []
    for record in output.rstrip("\n").split(RECORD_SEPARATOR):
        if not record:
            continue
        fields = record.split(FIELD_SEPARATOR)
        if len(fields) != 6:
            raise AppleScriptError("Music returned track data in an unexpected format.")
        try:
            track_duration = int(fields[4]) if fields[4] else None
        except ValueError as error:
            raise AppleScriptError("Music returned an invalid track duration.") from error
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
    return parse_tracks(run_applescript(READ_MISSING_TRACKS_SCRIPT, target_artist))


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
        return None, "LRCLIB marks this track as instrumental"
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
    if result not in {"UPDATED", "SKIPPED", "NOT_FOUND", "AMBIGUOUS", "OUT_OF_SCOPE", "CHANGED"}:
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
                    print(f"PREVIEW: LRCLIB match for {track.artist} - {track.title} ({track.album})")
                    logging.info("Previewed LRCLIB match: %s - %s (%s)", track.artist, track.title, track.album)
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
