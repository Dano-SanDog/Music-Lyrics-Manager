import gc
import time
import tkinter as tk
import unittest
from tkinter import ttk
from unittest.mock import patch

from gui import LyricsWindow, Preview, tracks_for_selection
from main import Alternative, RateLimitError, Track


class SelectionTests(unittest.TestCase):
    def test_selects_songs_from_overlapping_album_and_song_nodes_once(self) -> None:
        tracks = [
            Track("1", "Song 1", "Artist", "Album", 200),
            Track("2", "Song 2", "Artist", "Album", 210),
            Track("3", "Other", "Artist", "Other Album", 220),
        ]
        nodes = {"album": {"1", "2"}, "song": {"1"}, "other": {"3"}}
        self.assertEqual(tracks_for_selection(tracks, nodes, ("album", "song")), tracks[:2])


class WindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.window = LyricsWindow(self.root)
        self.tracks = [
            Track("1", "Song 1", "Artist", "Album", 200, "Album Artist"),
            Track("2", "Song 2", "Artist", "Other Album", 210, "Album Artist"),
        ]

    def tearDown(self) -> None:
        self.window.executor.shutdown(wait=True)
        self.root.destroy()
        del self.window, self.root
        # Tk objects must be finalized on the main thread, not a later worker thread.
        gc.collect()

    def finish_operation(self) -> None:
        deadline = time.monotonic() + 5
        while self.window.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.root.update()
        self.assertFalse(self.window.busy, "Window operation did not finish")

    def test_select_album_preview_and_apply_only_that_album(self) -> None:
        self.window.populate_library(self.tracks)
        artist_node = self.window.tree.get_children()[0]
        album_node = self.window.tree.get_children(artist_node)[0]
        self.window.tree.selection_set(album_node)
        self.root.update()

        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")) as fetch, \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_preview()
            self.finish_operation()
            fetch.assert_called_once_with(self.tracks[0])
            write.assert_not_called()
            self.assertEqual(len(self.window.preview), 1)

            self.window.start_apply()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[0], "Example text", target_artist="")

    def test_selecting_results_shows_only_their_lyrics_without_writing(self) -> None:
        self.root.deiconify()
        tracks = self.tracks + [Track("3", "Song 3", "Artist", "Album", 220, "Album Artist")]
        self.window.populate_library(tracks)
        self.window.select_all()
        self.root.update()
        responses = {
            "1": ("First line\nSecond line", "matched"),
            "2": ("Different lyrics", "matched"),
            "3": (None, "no LRCLIB match"),
        }
        with patch("gui.fetch_lrclib_lyrics", side_effect=lambda track: responses[track.persistent_id]), \
             patch("gui.set_lyrics_if_empty") as write:
            self.window.start_preview()
            self.finish_operation()
            for track_id, expected in (("1", "First line\nSecond line"), ("2", "Different lyrics"), ("3", "")):
                index = next(
                    index for index, item in enumerate(self.window.preview)
                    if item.track.persistent_id == track_id
                )
                self.window.results.selection_set(str(index))
                self.root.update()
                self.assertEqual(self.window.lyrics_preview.get("1.0", "end-1c"), expected)
                self.assertEqual(str(self.window.lyrics_preview["state"]), "disabled")
            write.assert_not_called()
            self.assertEqual(str(self.window.apply_button["state"]), "normal")

            index = next(index for index, item in enumerate(self.window.preview) if item.lyrics is not None)
            self.window.results.selection_set(str(index))
            self.root.update()
            self.window.clear_preview()
            self.assertEqual(self.window.lyrics_preview.get("1.0", "end-1c"), "")

    def test_applying_preview_clears_displayed_lyrics(self) -> None:
        self.root.deiconify()
        self.window.populate_library([self.tracks[0]])
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")), \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED"), \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_preview()
            self.finish_operation()
            self.window.results.selection_set("0")
            self.root.update()
            self.assertEqual(self.window.lyrics_preview.get("1.0", "end-1c"), "Example text")
            self.window.start_apply()
            self.assertEqual(self.window.lyrics_preview.get("1.0", "end-1c"), "")
            self.finish_operation()
            self.assertEqual(self.window.lyrics_preview.get("1.0", "end-1c"), "")

    def test_changing_selection_discards_preview(self) -> None:
        self.window.populate_library(self.tracks)
        artist_node = self.window.tree.get_children()[0]
        first, second = self.window.tree.get_children(artist_node)
        self.window.tree.selection_set(first)
        self.root.update()

        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")):
            self.window.start_preview()
            self.finish_operation()
        self.assertEqual(len(self.window.preview), 1)
        self.window.tree.selection_set(second)
        self.root.update()
        self.assertEqual(self.window.preview, [])
        self.assertEqual(str(self.window.apply_button["state"]), "disabled")

    def test_select_entire_library_and_load_scope(self) -> None:
        with patch("gui.scan_library_tracks", return_value=self.tracks) as scan:
            self.window.load_library()
            self.finish_operation()
            scan.assert_called_once_with()
        self.window.select_all()
        self.root.update()
        selected = tracks_for_selection(
            self.window.tracks, self.window.node_tracks, self.window.tree.selection()
        )
        self.assertEqual(selected, self.tracks)

    def test_stopped_preview_cannot_be_applied(self) -> None:
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()

        def stop_after_first(_track: Track) -> tuple[str | None, str]:
            self.window.cancel_event.set()
            return "Example text", "matched"

        with patch("gui.fetch_lrclib_lyrics", side_effect=stop_after_first) as fetch:
            self.window.start_preview()
            self.finish_operation()
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.window.preview, [])
        self.assertEqual(str(self.window.apply_button["state"]), "disabled")

    def test_library_displays_all_tracks_but_previews_only_missing_lyrics(self) -> None:
        tracks = [
            self.tracks[0],
            Track("2", "Song 2", "Artist", "Other Album", 210, "Album Artist", "present"),
            Track("3", "Song 3", "Artist", "Other Album", 220, "Album Artist", "unavailable", "Not readable"),
        ]
        self.window.populate_library(tracks)
        self.window.select_all()
        self.root.update()
        self.assertIn("Loaded 3 tracks: 1 missing lyrics, 1 unavailable", self.window.status.get())
        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")) as fetch:
            self.window.start_preview()
            self.finish_operation()
            fetch.assert_called_once_with(tracks[0])
        self.assertEqual(len(self.window.preview), 1)

    def test_lrclib_instrumental_is_visible_in_preview_and_requires_confirmation(self) -> None:
        self.window.populate_library([self.tracks[0]])
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=("instrumental", "instrumental")), \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_preview()
            self.finish_operation()
            self.assertEqual(self.window.preview[0].status, "Instrumental (LRCLIB)")
            write.assert_not_called()
            self.window.start_apply()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[0], "instrumental", target_artist="")

    def test_manually_mark_one_song_as_instrumental(self) -> None:
        tracks = [
            self.tracks[0],
            Track("2", "Song 2", "Artist", "Other Album", 210, "Album Artist", "present"),
        ]
        self.window.populate_library(tracks)
        self.window.select_all()
        self.root.update()
        self.assertEqual(str(self.window.instrumental_button["state"]), "disabled")
        artist = self.window.tree.get_children()[0]
        album = self.window.tree.get_children(artist)[0]
        self.window.tree.selection_set(album)
        self.root.update()
        self.assertEqual(str(self.window.instrumental_button["state"]), "normal")
        with patch("gui.messagebox.askyesno", side_effect=[False, True]) as confirm, \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write:
            self.window.instrumental_button.invoke()
            write.assert_not_called()
            self.assertEqual(self.window.preview[0].lyrics, "instrumental")
            self.assertEqual(self.window.preview[0].status, "Instrumental (manually marked)")
            self.window.start_apply()
            self.finish_operation()
            self.assertEqual(confirm.call_count, 2)
            write.assert_called_once_with(tracks[0], "instrumental", target_artist="")

    def test_manual_instrumental_excludes_existing_lyrics_and_unknown_duration(self) -> None:
        for track in (
            Track("1", "Song", "Artist", "Album", 200, lyrics_state="present"),
            Track("1", "Song", "Artist", "Album", None),
        ):
            with self.subTest(track=track):
                self.window.populate_library([track])
                self.window.select_all()
                self.root.update()
                self.assertEqual(str(self.window.instrumental_button["state"]), "disabled")
                with patch("gui.set_lyrics_if_empty") as write:
                    self.window.mark_instrumental()
                    write.assert_not_called()

    def test_missing_filter_shows_only_missing_tracks_and_toggles_back(self) -> None:
        tracks = [
            self.tracks[0],
            Track("2", "Song 2", "Artist", "Other Album", 210, "Album Artist", "present"),
            Track("3", "Song 3", "Artist", "Other Album", 220, "Album Artist", "unavailable"),
        ]
        self.window.populate_library(tracks)
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")):
            self.window.start_preview()
            self.finish_operation()
        self.assertEqual(len(self.window.preview), 1)

        self.window.missing_button.invoke()

        visible_ids = set().union(*self.window.node_tracks.values())
        self.assertEqual(visible_ids, {"1"})
        self.assertEqual(self.window.preview, [])
        self.assertEqual(self.window.missing_button["text"], "Show All Songs")
        self.assertEqual(self.window.all_button["text"], "Select Visible Songs")
        self.assertEqual(self.window.status.get(), "Showing only tracks with missing lyrics: 1.")
        self.window.select_all()
        selected = tracks_for_selection(
            self.window.tracks, self.window.node_tracks, self.window.tree.selection()
        )
        self.assertEqual(selected, [tracks[0]])

        self.window.missing_button.invoke()

        visible_ids = set().union(*self.window.node_tracks.values())
        self.assertEqual(visible_ids, {"1", "2", "3"})
        self.assertEqual(self.window.missing_button["text"], "Show Missing Lyrics")
        self.assertEqual(self.window.all_button["text"], "Select Entire Library")

    def test_filter_with_no_missing_songs_can_be_reversed(self) -> None:
        self.window.populate_library([
            Track("1", "Song", "Artist", "Album", 200, lyrics_state="present"),
        ])
        self.window.missing_button.invoke()
        self.assertEqual(self.window.tree.get_children(), ())
        self.assertEqual(str(self.window.all_button["state"]), "disabled")
        self.assertEqual(str(self.window.missing_button["state"]), "normal")
        self.window.missing_button.invoke()
        self.assertTrue(self.window.tree.get_children())

    def test_transcription_is_editable_and_requires_approval_before_write(self) -> None:
        self.root.deiconify()
        self.window.populate_library([self.tracks[0]])
        self.window.select_all()
        self.root.update()
        with patch("gui.transcribe_track", return_value="Draft words") as transcribe, \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.transcribe_button.invoke()
            self.finish_operation()
            transcribe.assert_called_once_with(self.tracks[0])
            write.assert_not_called()
            self.assertEqual(self.window.preview, [])
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            text = next(child for child in frame.winfo_children() if isinstance(child, tk.Text))
            self.assertEqual(text.get("1.0", "end-1c"), "Draft words")
            text.delete("1.0", "end")
            text.insert("1.0", "Reviewed words")
            actions = frame.winfo_children()[-1]
            approve = next(child for child in actions.winfo_children() if child["text"] == "Use These Lyrics")
            self.assertEqual(self.window.tracks[0].lyrics_state, "missing")
            approve.invoke()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[0], "Reviewed words", target_artist="")
            self.assertEqual(self.window.tracks[0].lyrics_state, "present")

    def test_transcription_button_requires_one_missing_track(self) -> None:
        self.window.populate_library([
            self.tracks[0],
            Track("2", "Song 2", "Artist", "Other Album", 210, lyrics_state="present"),
        ])
        self.window.select_all()
        self.root.update()
        self.assertEqual(str(self.window.transcribe_button["state"]), "disabled")
        artist = self.window.tree.get_children()[0]
        album = self.window.tree.get_children(artist)[0]
        self.window.tree.selection_set(album)
        self.root.update()
        self.assertEqual(str(self.window.transcribe_button["state"]), "normal")

    def test_declining_transcription_save_keeps_reviewed_preview(self) -> None:
        self.root.deiconify()
        self.window.populate_library([self.tracks[0]])
        self.window.select_all()
        self.root.update()
        with patch("gui.transcribe_track", return_value="Draft words"), \
             patch("gui.set_lyrics_if_empty") as write, \
             patch("gui.messagebox.askyesno", return_value=False) as confirm:
            self.window.transcribe_button.invoke()
            self.finish_operation()
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            actions = frame.winfo_children()[-1]
            approve = next(child for child in actions.winfo_children() if child["text"] == "Use These Lyrics")
            approve.invoke()
            confirm.assert_called_once()
            write.assert_not_called()
            self.assertEqual(self.window.preview[0].lyrics, "Draft words")

    def test_toolbar_buttons_fit_minimum_window_width(self) -> None:
        self.root.geometry("700x500")
        self.root.deiconify()
        self.root.update()
        for button in (
            self.window.load_button, self.window.all_button, self.window.missing_button,
            self.window.preview_button, self.window.apply_button, self.window.cancel_button,
            self.window.transcribe_button, self.window.instrumental_button,
        ):
            with self.subTest(button=button["text"]):
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
        self.assertGreater(self.window.results.winfo_height(), 30)
        self.assertGreater(self.window.lyrics_preview.winfo_height(), 30)
        self.assertLessEqual(
            self.window.lyrics_preview.winfo_rooty() + self.window.lyrics_preview.winfo_height(),
            self.root.winfo_rooty() + self.root.winfo_height(),
        )

    def test_write_not_retained_by_music_is_not_reported_as_updated(self) -> None:
        self.window.populate_library(self.tracks)
        artist_node = self.window.tree.get_children()[0]
        album_node = self.window.tree.get_children(artist_node)[0]
        self.window.tree.selection_set(album_node)
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=("Example text", "matched")), \
             patch("gui.set_lyrics_if_empty", return_value="NOT_SAVED"), \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_preview()
            self.finish_operation()
            self.window.start_apply()
            self.finish_operation()
        self.assertIn("0 songs updated", self.window.status.get())
        values = self.window.results.item(self.window.results.get_children()[0], "values")
        self.assertEqual(values[3], "Not saved by Music")
        self.assertEqual(self.window.tracks[0].lyrics_state, "missing")

    def test_saved_songs_update_filter_and_failed_songs_remain_missing(self) -> None:
        self.window.populate_library(self.tracks)
        self.window.toggle_missing_filter()
        artist = self.window.tree.get_children()[0]
        album = self.window.tree.get_children(artist)[0]
        song = self.window.tree.get_children(album)[0]
        self.window.tree.selection_set(song)
        self.root.update()
        self.window.preview = [
            Preview(self.tracks[0], "First lyrics", "Approved alternative"),
            Preview(self.tracks[1], "Second lyrics", "Match found"),
        ]
        with patch("gui.set_lyrics_if_empty", side_effect=["UPDATED", "NOT_SAVED"]), \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_apply()
            self.finish_operation()

        self.assertEqual([track.lyrics_state for track in self.window.tracks], ["present", "missing"])
        self.assertEqual(set().union(*self.window.node_tracks.values()), {"2"})
        self.assertEqual(len(self.window.results.get_children()), 2)
        self.window.toggle_missing_filter()
        artist = self.window.tree.get_children()[0]
        album = self.window.tree.get_children(artist)[0]
        song = self.window.tree.get_children(album)[0]
        self.assertEqual(self.window.tree.set(song, "lyrics"), "Already present")

    def test_stopped_apply_updates_successful_songs_only(self) -> None:
        self.window.populate_library(self.tracks)
        self.window.preview = [
            Preview(track, "Lyrics", "Match found") for track in self.tracks
        ]

        def stop_after_first(_track: Track, _lyrics: str, target_artist: str) -> str:
            self.window.cancel_event.set()
            return "UPDATED"

        with patch("gui.set_lyrics_if_empty", side_effect=stop_after_first), \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_apply()
            self.finish_operation()
        self.assertEqual([track.lyrics_state for track in self.window.tracks], ["present", "missing"])
        self.assertIn("Stopped: 1 songs updated", self.window.status.get())

    def test_saving_last_missing_song_leaves_filter_reversible(self) -> None:
        self.window.populate_library([self.tracks[0]])
        self.window.toggle_missing_filter()
        self.window.select_all()
        self.root.update()
        self.window.preview = [Preview(self.tracks[0], "Lyrics", "Match found")]
        with patch("gui.set_lyrics_if_empty", return_value="UPDATED"), \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_apply()
            self.finish_operation()
        self.assertEqual(self.window.tree.get_children(), ())
        self.assertEqual(str(self.window.all_button["state"]), "disabled")
        self.assertEqual(len(self.window.results.get_children()), 1)
        self.window.toggle_missing_filter()
        self.assertTrue(self.window.tree.get_children())

    def test_rate_limit_displays_error_and_cannot_apply(self) -> None:
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", side_effect=RateLimitError("Please wait")), \
             patch("gui.messagebox.showerror") as showerror:
            self.window.start_preview()
            self.finish_operation()
            showerror.assert_called_once()
        self.assertEqual(self.window.preview, [])
        self.assertEqual(str(self.window.apply_button["state"]), "disabled")

    def test_alternative_requires_individual_approval_before_apply(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        artist_node = self.window.tree.get_children()[0]
        album_node = self.window.tree.get_children(artist_node)[0]
        self.window.tree.selection_set(album_node)
        self.root.update()
        alternative = Alternative(42, "Song 1 (Live)", "Artist", "Live Album", 220, "Example")
        other = Alternative(43, "Song 1", "Artist", "Studio Album", 200, "Other lyrics")

        with patch("gui.fetch_lrclib_lyrics", return_value=(None, "no LRCLIB match")), \
             patch("gui.find_lrclib_alternatives", return_value=[alternative, other]), \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.start_preview()
            self.finish_operation()
            self.window.results.selection_set("0")
            self.root.update()
            self.window.start_alternatives()
            self.finish_operation()
            self.assertIsNone(self.window.preview[0].lyrics)
            write.assert_not_called()

            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            candidates = next(child for child in frame.winfo_children() if isinstance(child, ttk.Treeview))
            candidates.selection_set("0")
            self.root.update()
            lyrics_preview = next(child for child in frame.winfo_children() if isinstance(child, tk.Text))
            self.assertEqual(lyrics_preview.get("1.0", "end-1c"), "Example")
            self.assertIsNone(self.window.preview[0].lyrics)
            write.assert_not_called()
            candidates.selection_set("1")
            self.root.update()
            self.assertEqual(lyrics_preview.get("1.0", "end-1c"), "Other lyrics")
            candidates.selection_set("0")
            self.root.update()
            actions = frame.winfo_children()[-1]
            approve = next(child for child in actions.winfo_children() if child["text"] == "Use Selected Match")
            approve.invoke()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[0], "Example", target_artist="")
            self.assertIsNone(self.window.preview[0].lyrics)
            self.assertEqual(str(self.window.apply_button["state"]), "disabled")
            self.assertEqual(self.window.tracks[0].lyrics_state, "present")
            song = self.window.tree.get_children(album_node)[0]
            self.assertEqual(self.window.tree.set(song, "lyrics"), "Already present")

    def test_external_source_does_not_approve_or_write_automatically(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        candidate = Alternative(None, "Song 1", "Artist", "Unknown", None, "Example", "lyrics.ovh")
        with patch("gui.fetch_lrclib_lyrics", return_value=(None, "no LRCLIB match")), \
             patch("gui.fetch_external_alternative", return_value=[candidate]) as fetch, \
             patch("gui.set_lyrics_if_empty") as write:
            self.window.start_preview()
            self.finish_operation()
            self.window.results.selection_set("0")
            self.root.update()
            self.window.source.set("lyrics.ovh")
            self.window.start_alternatives()
            self.finish_operation()
            fetch.assert_called_once_with(self.tracks[0], "lyrics.ovh", None)
            self.assertIsNone(self.window.preview[0].lyrics)
            write.assert_not_called()
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            dialog.destroy()
            self.assertIsNone(self.window.preview[0].lyrics)

    def test_wikisource_paste_requires_approval_and_confirmation(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=(None, "no LRCLIB match")), \
             patch("gui.webbrowser.open", return_value=True) as browser, \
             patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True) as confirm:
            self.window.start_preview()
            self.finish_operation()
            self.window.results.selection_set("0")
            self.root.update()
            self.window.source.set("Wikisource")
            self.window.start_alternatives()
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            search = next(child for child in frame.winfo_children()
                          if isinstance(child, ttk.Button) and child["text"] == "Open Wikisource Search")
            search.invoke()
            self.assertIn("en.wikisource.org", browser.call_args.args[0])
            lyrics = next(child for child in frame.winfo_children() if isinstance(child, tk.Text))
            lyrics.insert("1.0", "Example")
            self.assertIsNone(self.window.preview[0].lyrics)
            write.assert_not_called()
            actions = frame.winfo_children()[-1]
            approve = next(child for child in actions.winfo_children() if child["text"] == "Use These Lyrics")
            approve.invoke()
            self.finish_operation()
            confirm.assert_called_once()
            write.assert_called_once_with(self.tracks[0], "Example", target_artist="")

    def test_alternative_save_only_writes_selected_song_and_keeps_other_previews(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        self.window.preview = [
            Preview(self.tracks[0], None, "No match"),
            Preview(self.tracks[1], "Other approved lyrics", "Match found"),
        ]
        candidate = Alternative(None, "Song 1", "Artist", "Unknown", None, "Example", "lyrics.ovh")
        with patch("gui.set_lyrics_if_empty", return_value="NOT_SAVED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.show_alternatives(0, [candidate])
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            candidates = next(child for child in frame.winfo_children() if isinstance(child, ttk.Treeview))
            candidates.selection_set("0")
            actions = frame.winfo_children()[-1]
            next(child for child in actions.winfo_children() if child["text"] == "Use Selected Match").invoke()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[0], "Example", target_artist="")
        self.assertEqual(self.window.preview[0].status, "Not saved by Music")
        self.assertEqual(self.window.preview[1].lyrics, "Other approved lyrics")
        self.assertEqual(str(self.window.apply_button["state"]), "normal")

    def test_declining_alternative_save_keeps_reviewed_preview(self) -> None:
        self.root.deiconify()
        self.window.populate_library([self.tracks[0]])
        self.window.select_all()
        self.root.update()
        self.window.preview = [Preview(self.tracks[0], None, "No match")]
        candidate = Alternative(None, "Song 1", "Artist", "Unknown", None, "Example", "lyrics.ovh")
        with patch("gui.set_lyrics_if_empty") as write, \
             patch("gui.messagebox.askyesno", return_value=False) as confirm:
            self.window.show_alternatives(0, [candidate])
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            candidates = next(child for child in frame.winfo_children() if isinstance(child, ttk.Treeview))
            candidates.selection_set("0")
            actions = frame.winfo_children()[-1]
            next(child for child in actions.winfo_children() if child["text"] == "Use Selected Match").invoke()
            confirm.assert_called_once()
            write.assert_not_called()
        self.assertEqual(self.window.preview[0].lyrics, "Example")
        self.assertEqual(str(self.window.apply_button["state"]), "normal")

    def test_saving_later_alternative_preserves_other_preview_and_cannot_review_saved_song(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        self.window.preview = [
            Preview(self.tracks[0], "Other approved lyrics", "Match found"),
            Preview(self.tracks[1], None, "No match"),
        ]
        candidate = Alternative(None, "Song 2", "Artist", "Unknown", None, "Example", "lyrics.ovh")
        with patch("gui.set_lyrics_if_empty", return_value="UPDATED") as write, \
             patch("gui.messagebox.askyesno", return_value=True):
            self.window.show_alternatives(1, [candidate])
            dialog = next(child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel))
            frame = dialog.winfo_children()[0]
            candidates = next(child for child in frame.winfo_children() if isinstance(child, ttk.Treeview))
            candidates.selection_set("0")
            actions = frame.winfo_children()[-1]
            next(child for child in actions.winfo_children() if child["text"] == "Use Selected Match").invoke()
            self.finish_operation()
            write.assert_called_once_with(self.tracks[1], "Example", target_artist="")
        self.assertEqual(self.window.preview[0].lyrics, "Other approved lyrics")
        self.assertEqual(self.window.preview[1].status, "UPDATED")
        self.window.results.selection_set("1")
        self.root.update()
        self.assertEqual(str(self.window.review_button["state"]), "disabled")

    def test_lyrica_search_uses_local_server(self) -> None:
        self.root.deiconify()
        self.window.populate_library(self.tracks)
        self.window.select_all()
        self.root.update()
        with patch("gui.fetch_lrclib_lyrics", return_value=(None, "no LRCLIB match")), \
             patch.object(self.window.lyrica_server, "start", return_value=12345) as start, \
             patch("gui.fetch_external_alternative", return_value=[]) as fetch:
            self.window.start_preview()
            self.finish_operation()
            self.window.results.selection_set("0")
            self.root.update()
            self.window.source.set("Lyrica")
            self.window.start_alternatives()
            self.finish_operation()
            start.assert_called_once()
            fetch.assert_called_once_with(self.tracks[0], "Lyrica", 12345)
            self.assertIsNone(self.window.preview[0].lyrics)


if __name__ == "__main__":
    unittest.main()
