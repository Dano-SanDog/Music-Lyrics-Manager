from __future__ import annotations

import re
import subprocess
from pathlib import Path

from main import AppleScriptError, Track, run_applescript


MODEL = "mlx-community/whisper-small-mlx"

LOCAL_TRACK_LOCATION_SCRIPT = r"""
on run argv
    set targetId to item 1 of argv
    set expectedTitle to item 2 of argv
    set expectedArtist to item 3 of argv
    set expectedAlbum to item 4 of argv
    set expectedDuration to item 5 of argv as integer
    set expectedAlbumArtist to item 6 of argv

    tell application "Music"
        set matches to every track of library playlist 1 whose persistent ID is targetId
        if (count of matches) is not 1 then error "The selected track was not found uniquely in Music."
        set targetTrack to item 1 of matches
        if class of targetTrack is not file track then error "The selected track is not a local file track."
        set albumArtist to album artist of targetTrack
        if albumArtist is missing value then set albumArtist to ""
        set trackSeconds to duration of targetTrack
        if trackSeconds is missing value then error "The selected track has no duration."
        if name of targetTrack is not expectedTitle or artist of targetTrack is not expectedArtist or album of targetTrack is not expectedAlbum or (round trackSeconds) is not expectedDuration or albumArtist is not expectedAlbumArtist then error "The selected track changed. Reload the library."
        set currentLyrics to lyrics of targetTrack
        if currentLyrics is not missing value and currentLyrics is not "" then error "This track already has lyrics."
        set trackLocation to location of targetTrack
        if trackLocation is missing value then error "The selected track has no local audio file."
        return POSIX path of trackLocation
    end tell
end run
"""


def local_track_path(track: Track) -> Path:
    if track.duration is None or not 1 <= track.duration <= 3600:
        raise AppleScriptError("The selected track needs a valid duration in Music.")
    location = run_applescript(
        LOCAL_TRACK_LOCATION_SCRIPT,
        track.persistent_id, track.title, track.artist, track.album,
        str(track.duration), track.album_artist,
    )
    if not location:
        raise AppleScriptError("Music returned an empty audio file location.")
    path = Path(location)
    if not path.is_file():
        raise FileNotFoundError(f"The audio file is not available locally: {path}")
    return path


def transcribe_audio(path: Path) -> str:
    try:
        import imageio_ffmpeg
        import mlx_whisper
        import numpy as np
    except ImportError as error:
        raise RuntimeError(
            "Transcription dependencies are missing. Run "
            "python -m pip install -r requirements-transcription.txt."
        ) from error

    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(path),
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", "16000", "-",
    ]
    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Could not decode the audio file: {detail or 'FFmpeg failed.'}")
    if not result.stdout:
        raise RuntimeError("The audio file contained no decodable audio.")
    audio = np.frombuffer(result.stdout, dtype="<i2").astype(np.float32) / 32768.0
    transcription = mlx_whisper.transcribe(audio, path_or_hf_repo=MODEL, verbose=None)
    text = transcription.get("text")
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise RuntimeError("Whisper returned no usable transcript.")
    text = text.strip()
    formatted = re.sub(r'([.!?]["\u201d\u2019]*)[ \t]+(?=\S)', r"\1\n", text)
    segments = transcription.get("segments")
    if "\n" not in formatted and isinstance(segments, list):
        parts = [
            segment["text"].strip()
            for segment in segments
            if isinstance(segment, dict) and isinstance(segment.get("text"), str)
            and segment["text"].strip()
        ]
        if len(parts) > 1 and " ".join(" ".join(parts).split()) == " ".join(text.split()):
            return "\n".join(parts)
    return formatted


def transcribe_track(track: Track) -> str:
    path = local_track_path(track)
    before = path.stat()
    text = transcribe_audio(path)
    if local_track_path(track) != path:
        raise RuntimeError("The track's audio file changed during transcription. Reload the library.")
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise RuntimeError("The audio file changed during transcription. Try again.")
    return text
