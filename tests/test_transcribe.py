import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import AppleScriptError, Track
from transcribe import local_track_path, transcribe_track


class TranscriptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.track = Track("AB12", "Song", "Artist", "Album", 200)

    def test_location_uses_music_track_identity_and_requires_local_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.m4a"
            path.write_bytes(b"audio")
            with patch("transcribe.run_applescript", return_value=str(path)) as script:
                self.assertEqual(local_track_path(self.track), path)
                self.assertEqual(
                    script.call_args.args[1:],
                    ("AB12", "Song", "Artist", "Album", "200", ""),
                )
            with patch("transcribe.run_applescript", return_value=str(path / "missing")):
                with self.assertRaises(FileNotFoundError):
                    local_track_path(self.track)

    def test_missing_duration_is_rejected_before_music_access(self) -> None:
        track = Track("AB12", "Song", "Artist", "Album", None)
        with patch("transcribe.run_applescript") as script:
            with self.assertRaisesRegex(AppleScriptError, "valid duration"):
                local_track_path(track)
            script.assert_not_called()

    def test_transcription_rejects_audio_changed_during_processing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.m4a"
            path.write_bytes(b"original")

            def change_audio(_path: Path) -> str:
                path.write_bytes(b"changed content")
                return "Draft text"

            with patch("transcribe.local_track_path", return_value=path), \
                 patch("transcribe.transcribe_audio", side_effect=change_audio):
                with self.assertRaisesRegex(RuntimeError, "changed during transcription"):
                    transcribe_track(self.track)

    def test_transcription_rejects_changed_track_location(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.m4a"
            path.write_bytes(b"audio")
            with patch("transcribe.local_track_path", side_effect=[path, path.with_name("other.m4a")]), \
                 patch("transcribe.transcribe_audio", return_value="Draft text"):
                with self.assertRaisesRegex(RuntimeError, "audio file changed"):
                    transcribe_track(self.track)


if __name__ == "__main__":
    unittest.main()
