from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
import urllib.parse
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from tkinter import messagebox, ttk
from typing import Callable

from main import (
    Alternative,
    AppleScriptError,
    INSTRUMENTAL_LYRICS,
    LyricsServiceError,
    LyricaServer,
    RateLimitError,
    Track,
    configure_logging,
    fetch_lrclib_lyrics,
    fetch_external_alternative,
    find_lrclib_alternatives,
    scan_library_tracks,
    set_lyrics_if_empty,
    simplified_title,
)
from transcribe import transcribe_track


@dataclass(frozen=True)
class Preview:
    track: Track
    lyrics: str | None
    status: str


@dataclass(frozen=True)
class WorkResult:
    tracks: list[Track] | None = None
    previews: list[Preview] | None = None
    alternatives: list[Alternative] | None = None
    transcript: str | None = None
    transcript_track: Track | None = None
    cancelled: bool = False
    apply_index: int | None = None


def tracks_for_selection(
    tracks: list[Track], node_tracks: dict[str, set[str]], selected: tuple[str, ...]
) -> list[Track]:
    selected_ids: set[str] = set()
    for node in selected:
        selected_ids.update(node_tracks.get(node, set()))
    return [track for track in tracks if track.persistent_id in selected_ids]


class LyricsWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("Music Lyrics Manager")
        root.geometry("1000x700")
        root.minsize(700, 500)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.tracks: list[Track] = []
        self.node_tracks: dict[str, set[str]] = {}
        self.library_selection: tuple[str, ...] = ()
        self.show_missing_only = False
        self.preview: list[Preview] = []
        self.progress: queue.Queue[str] = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future: Future[WorkResult] | None = None
        self.operation = ""
        self.review_index: int | None = None
        self.lyrica_server = LyricaServer()
        self.cancel_event = threading.Event()
        self.busy = False

        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Select songs or albums", font=("", 16, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text="All library tracks are shown. Songs with lyrics are never overwritten.",
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            frame,
            text="Preview sends selected song titles, artists, albums and durations to LRCLIB.",
        ).pack(anchor="w", pady=(0, 8))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        self.load_button = ttk.Button(buttons, text="Load Library", command=self.load_library)
        self.load_button.pack(side="left")
        self.all_button = ttk.Button(buttons, text="Select Entire Library", command=self.select_all)
        self.all_button.pack(side="left", padx=6)
        self.missing_button = ttk.Button(
            buttons, text="Show Missing Lyrics", command=self.toggle_missing_filter
        )
        self.missing_button.pack(side="left")
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(4, 0))
        self.preview_button = ttk.Button(actions, text="Preview Lyrics", command=self.start_preview)
        self.preview_button.pack(side="left")
        self.apply_button = ttk.Button(actions, text="Add Previewed Lyrics", command=self.start_apply)
        self.apply_button.pack(side="left", padx=6)
        self.cancel_button = ttk.Button(actions, text="Stop", command=self.cancel)
        self.cancel_button.pack(side="left")
        self.transcribe_button = ttk.Button(
            actions, text="Transcribe Song", command=self.start_transcription
        )
        self.transcribe_button.pack(side="left", padx=6)

        self.status = tk.StringVar(value="Click Load Library to find songs without lyrics.")
        ttk.Label(frame, textvariable=self.status, wraplength=950).pack(anchor="w", pady=8)

        panes = ttk.Panedwindow(frame, orient="vertical")
        panes.pack(fill="both", expand=True)
        library_frame = ttk.Frame(panes)
        result_frame = ttk.Frame(panes)
        lyrics_frame = ttk.Frame(panes)
        panes.add(library_frame, weight=3)
        panes.add(result_frame, weight=2)
        panes.add(lyrics_frame, weight=2)

        library_header = ttk.Frame(library_frame)
        library_header.pack(fill="x")
        ttk.Label(library_header, text="Library: artists, albums and songs").pack(side="left")
        self.instrumental_button = ttk.Button(
            library_header, text="Mark Instrumental", command=self.mark_instrumental
        )
        self.instrumental_button.pack(side="right")
        self.tree = ttk.Treeview(
            library_frame, columns=("artist", "album", "lyrics"), selectmode="extended", height=4
        )
        self.tree.heading("#0", text="Artist / Album / Song")
        self.tree.heading("artist", text="Song artist")
        self.tree.heading("album", text="Album")
        self.tree.heading("lyrics", text="Lyrics")
        self.tree.column("#0", width=400)
        self.tree.column("artist", width=200)
        self.tree.column("album", width=250)
        self.tree.column("lyrics", width=120)
        library_scroll = ttk.Scrollbar(library_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=library_scroll.set)
        library_scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)

        results_header = ttk.Frame(result_frame)
        results_header.pack(fill="x", pady=(8, 0))
        ttk.Label(results_header, text="Preview / results").pack(side="left")
        self.source = tk.StringVar(value="LRCLIB")
        self.source_selector = ttk.Combobox(
            results_header, textvariable=self.source, state="readonly", width=12,
            values=("LRCLIB", "lyrics.ovh", "Lyrica", "Wikisource"),
        )
        self.source_selector.pack(side="right", padx=6)
        self.review_button = ttk.Button(
            results_header, text="Find Alternatives for Selected Song", command=self.start_alternatives
        )
        self.review_button.pack(side="right")
        self.results = ttk.Treeview(
            result_frame, columns=("song", "artist", "album", "status"),
            show="headings", selectmode="browse", height=3,
        )
        for column, title, width in (
            ("song", "Song", 240), ("artist", "Artist", 180),
            ("album", "Album", 210), ("status", "Result", 300),
        ):
            self.results.heading(column, text=title)
            self.results.column(column, width=width)
        result_scroll = ttk.Scrollbar(result_frame, orient="vertical", command=self.results.yview)
        self.results.configure(yscrollcommand=result_scroll.set)
        result_scroll.pack(side="right", fill="y")
        self.results.pack(fill="both", expand=True)
        self.results.bind("<<TreeviewSelect>>", self.result_selection_changed)

        ttk.Label(lyrics_frame, text="Lyrics for selected result (read-only)").pack(anchor="w", pady=(8, 0))
        lyrics_scroll = ttk.Scrollbar(lyrics_frame, orient="vertical")
        self.lyrics_preview = tk.Text(
            lyrics_frame, height=4, wrap="word", state="disabled", yscrollcommand=lyrics_scroll.set
        )
        lyrics_scroll.configure(command=self.lyrics_preview.yview)
        lyrics_scroll.pack(side="right", fill="y")
        self.lyrics_preview.pack(fill="both", expand=True)
        self.update_buttons()
        root.after(100, self.poll_events)

    def update_buttons(self) -> None:
        self.load_button.configure(state="disabled" if self.busy else "normal")
        self.all_button.configure(state="normal" if self.tree.get_children() and not self.busy else "disabled")
        self.missing_button.configure(state="normal" if self.tracks and not self.busy else "disabled")
        self.preview_button.configure(
            state="normal" if self.tree.selection() and not self.busy else "disabled"
        )
        selected_tracks = tracks_for_selection(self.tracks, self.node_tracks, self.tree.selection())
        self.transcribe_button.configure(
            state="normal" if (
                not self.busy and len(selected_tracks) == 1
                and selected_tracks[0].lyrics_state == "missing"
            ) else "disabled"
        )
        self.instrumental_button.configure(
            state="normal" if (
                not self.busy and len(selected_tracks) == 1
                and selected_tracks[0].lyrics_state == "missing"
                and selected_tracks[0].duration is not None
            ) else "disabled"
        )
        self.apply_button.configure(
            state="normal" if any(item.lyrics is not None for item in self.preview) and not self.busy else "disabled"
        )
        self.cancel_button.configure(
            state="normal" if self.busy and self.operation in {"preview", "apply", "alternatives"} else "disabled"
        )
        selected = self.results.selection()
        can_review = (
            not self.busy and bool(selected) and selected[0].isdigit()
            and int(selected[0]) < len(self.preview)
            and self.preview[int(selected[0])].lyrics is None
            and self.preview[int(selected[0])].track.lyrics_state == "missing"
        )
        self.review_button.configure(state="normal" if can_review else "disabled")
        self.source_selector.configure(state="disabled" if self.busy else "readonly")

    def clear_preview(self) -> None:
        self.preview = []
        self.results.delete(*self.results.get_children())
        self.show_selected_lyrics()
        self.update_buttons()

    def result_selection_changed(self, _event: tk.Event) -> None:
        self.show_selected_lyrics()
        self.update_buttons()

    def show_selected_lyrics(self) -> None:
        selected = self.results.selection()
        lyrics = None
        if selected and selected[0].isdigit():
            index = int(selected[0])
            if index < len(self.preview):
                lyrics = self.preview[index].lyrics
        self.lyrics_preview.configure(state="normal")
        self.lyrics_preview.delete("1.0", "end")
        if lyrics is not None:
            self.lyrics_preview.insert("1.0", lyrics)
        self.lyrics_preview.configure(state="disabled")

    def selection_changed(self, _event: tk.Event) -> None:
        selection = self.tree.selection()
        if not self.busy and selection != self.library_selection:
            self.clear_preview()
        self.library_selection = selection

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.tree.configure(selectmode="none" if busy else "extended")
        self.update_buttons()

    def start_worker(self, operation: str, work: Callable[[], WorkResult]) -> None:
        self.operation = operation
        self.cancel_event.clear()
        self.set_busy(True)
        self.future = self.executor.submit(work)

    def cancel(self) -> None:
        self.cancel_event.set()
        self.status.set("Stopping after the current song...")
        self.cancel_button.configure(state="disabled")

    def load_library(self) -> None:
        self.clear_preview()
        self.status.set("Loading all tracks from Music. Large libraries may take several minutes...")
        self.start_worker("load", lambda: WorkResult(tracks=scan_library_tracks()))

    def populate_library(self, tracks: list[Track]) -> None:
        self.tracks = sorted(
            tracks,
            key=lambda track: (
                (track.album_artist or track.artist).casefold(),
                track.album.casefold(),
                track.title.casefold(),
                track.persistent_id,
            ),
        )
        self.render_library()
        missing = sum(track.lyrics_state == "missing" for track in tracks)
        unavailable = sum(track.lyrics_state == "unavailable" for track in tracks)
        self.status.set(f"Loaded {len(tracks)} tracks: {missing} missing lyrics, {unavailable} unavailable.")
        self.update_buttons()

    def render_library(self) -> None:
        visible_tracks = [
            track for track in self.tracks
            if not self.show_missing_only or track.lyrics_state == "missing"
        ]
        self.tree.delete(*self.tree.get_children())
        self.node_tracks.clear()
        artists: dict[str, str] = {}
        albums: dict[tuple[str, str], str] = {}
        for track in visible_tracks:
            artist = track.album_artist or track.artist or "(Unknown artist)"
            album = track.album or "(Unknown album)"
            if artist not in artists:
                artist_node = self.tree.insert("", "end", text=artist)
                artists[artist] = artist_node
                self.node_tracks[artist_node] = set()
            artist_node = artists[artist]
            album_key = (artist, album)
            if album_key not in albums:
                album_node = self.tree.insert(artist_node, "end", text=album)
                albums[album_key] = album_node
                self.node_tracks[album_node] = set()
            album_node = albums[album_key]
            lyrics_label = {"missing": "Missing", "present": "Already present", "unavailable": "Unavailable"}[
                track.lyrics_state
            ]
            song_node = self.tree.insert(
                album_node, "end", text=track.title or "(Untitled)", values=(track.artist, track.album, lyrics_label)
            )
            self.node_tracks[song_node] = {track.persistent_id}
            self.node_tracks[album_node].add(track.persistent_id)
            self.node_tracks[artist_node].add(track.persistent_id)
        self.library_selection = self.tree.selection()

    def update_saved_tracks(self, updated_ids: set[str]) -> None:
        if not updated_ids:
            return
        self.tracks = [
            replace(track, lyrics_state="present", lyrics_error="")
            if track.persistent_id in updated_ids else track
            for track in self.tracks
        ]
        for artist in self.tree.get_children():
            for album in self.tree.get_children(artist):
                for song in self.tree.get_children(album):
                    if self.node_tracks[song].isdisjoint(updated_ids):
                        continue
                    if self.show_missing_only:
                        self.tree.delete(song)
                        del self.node_tracks[song]
                    else:
                        self.tree.set(song, "lyrics", "Already present")
                if self.show_missing_only:
                    self.node_tracks[album].difference_update(updated_ids)
                    if not self.node_tracks[album]:
                        self.tree.delete(album)
                        del self.node_tracks[album]
            if self.show_missing_only:
                self.node_tracks[artist].difference_update(updated_ids)
                if not self.node_tracks[artist]:
                    self.tree.delete(artist)
                    del self.node_tracks[artist]
        self.library_selection = self.tree.selection()

    def toggle_missing_filter(self) -> None:
        if not self.tracks or self.busy:
            return
        self.show_missing_only = not self.show_missing_only
        self.render_library()
        self.clear_preview()
        self.missing_button.configure(
            text="Show All Songs" if self.show_missing_only else "Show Missing Lyrics"
        )
        self.all_button.configure(
            text="Select Visible Songs" if self.show_missing_only else "Select Entire Library"
        )
        if self.show_missing_only:
            missing = sum(track.lyrics_state == "missing" for track in self.tracks)
            self.status.set(f"Showing only tracks with missing lyrics: {missing}.")
        else:
            self.status.set(f"Showing all {len(self.tracks)} library tracks.")
        self.update_buttons()

    def select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def mark_instrumental(self) -> None:
        selected = tracks_for_selection(self.tracks, self.node_tracks, self.tree.selection())
        if (
            self.busy or len(selected) != 1
            or selected[0].lyrics_state != "missing" or selected[0].duration is None
        ):
            return
        track = selected[0]
        self.preview = [Preview(track, INSTRUMENTAL_LYRICS, "Instrumental (manually marked)")]
        self.show_results(self.preview)
        self.status.set("Instrumental marked for preview. No lyrics have been changed.")
        self.update_buttons()
        self.start_apply()

    def start_transcription(self) -> None:
        selected = tracks_for_selection(self.tracks, self.node_tracks, self.tree.selection())
        if self.busy or len(selected) != 1 or selected[0].lyrics_state != "missing":
            return
        track = selected[0]
        self.clear_preview()
        self.status.set(
            f"Transcribing {track.artist} - {track.title} locally. "
            "The first run downloads the Whisper model and may take a while."
        )
        self.start_worker(
            "transcription",
            lambda: WorkResult(transcript=transcribe_track(track), transcript_track=track),
        )

    def show_transcription_review(self, track: Track, transcript: str) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Review local transcription")
        dialog.geometry("800x500")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"Your song: {track.artist} — {track.title}", wraplength=750).pack(anchor="w")
        ttk.Label(
            frame,
            text="Whisper can invent or miss words, especially in music. Listen, check and edit this draft.",
            wraplength=750,
        ).pack(anchor="w", pady=6)
        lyrics = tk.Text(frame, wrap="word")
        lyrics.insert("1.0", transcript)
        lyrics.pack(fill="both", expand=True, pady=8)

        def approve() -> None:
            text = lyrics.get("1.0", "end-1c")
            if not text.strip() or "\x00" in text:
                messagebox.showerror("No lyrics", "Enter valid lyrics before approving.", parent=dialog)
                return
            self.preview = [Preview(track, text, "Approved: local transcription")]
            logging.info("Approved local transcription for %s - %s", track.artist, track.title)
            dialog.destroy()
            self.show_results(self.preview)
            self.status.set("Transcription approved for preview. No lyrics have been changed.")
            self.update_buttons()
            self.start_apply()

        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(actions, text="Use These Lyrics", command=approve).pack(side="right", padx=8)

    def start_preview(self) -> None:
        selected = tracks_for_selection(self.tracks, self.node_tracks, self.tree.selection())
        if not selected:
            messagebox.showinfo("No songs selected", "Select songs or albums first.")
            return
        tracks = [track for track in selected if track.lyrics_state == "missing"]
        if not tracks:
            messagebox.showinfo(
                "No songs need lyrics",
                "The selected songs already have lyrics or their lyrics status is unavailable.",
            )
            return
        self.clear_preview()
        self.status.set(
            f"Searching LRCLIB for {len(tracks)} songs missing lyrics; "
            f"{len(selected) - len(tracks)} selected songs skipped."
        )

        def preview_tracks() -> WorkResult:
            results: list[Preview] = []
            for index, track in enumerate(tracks):
                if self.cancel_event.is_set():
                    return WorkResult(previews=results, cancelled=True)
                if index:
                    if self.cancel_event.wait(0.5):
                        return WorkResult(previews=results, cancelled=True)
                try:
                    lyrics, reason = fetch_lrclib_lyrics(track)
                except RateLimitError:
                    raise
                except LyricsServiceError as error:
                    logging.error("Preview failed for %s - %s: %s", track.artist, track.title, error)
                    results.append(Preview(track, None, f"Error: {error}"))
                else:
                    if reason == "instrumental" and lyrics is not None:
                        status = "Instrumental (LRCLIB)"
                    else:
                        status = "Match found" if lyrics is not None else f"Skipped: {reason}"
                    logging.info("Preview %s - %s: %s", track.artist, track.title, status)
                    results.append(Preview(track, lyrics, status))
                self.progress.put(f"Searching LRCLIB: {index + 1} of {len(tracks)} songs")
            return WorkResult(previews=results)

        self.start_worker("preview", preview_tracks)

    def show_results(self, results: list[Preview]) -> None:
        self.results.delete(*self.results.get_children())
        self.show_selected_lyrics()
        for index, item in enumerate(results):
            self.results.insert("", "end", iid=str(index), values=(
                item.track.title, item.track.artist, item.track.album, item.status
            ))

    def start_alternatives(self) -> None:
        selected = self.results.selection()
        if not selected or not selected[0].isdigit():
            return
        index = int(selected[0])
        if (
            index >= len(self.preview) or self.preview[index].lyrics is not None
            or self.preview[index].track.lyrics_state != "missing"
        ):
            return
        track = self.preview[index].track
        source = self.source.get()
        if source == "Wikisource":
            self.show_wikisource_review(index)
            return
        self.review_index = index
        self.status.set(f"Searching {source}: {track.artist} - {track.title}")

        def find_alternatives() -> WorkResult:
            if self.cancel_event.wait(0.5):
                return WorkResult(cancelled=True)
            if source == "LRCLIB":
                alternatives = find_lrclib_alternatives(track)
            else:
                port = self.lyrica_server.start() if source == "Lyrica" else None
                alternatives = fetch_external_alternative(track, source, port)
            if self.cancel_event.is_set():
                return WorkResult(cancelled=True)
            return WorkResult(alternatives=alternatives)

        self.start_worker("alternatives", find_alternatives)

    def show_alternatives(self, index: int, alternatives: list[Alternative]) -> None:
        track = self.preview[index].track
        if not alternatives:
            self.status.set(f"No alternatives returned for {track.artist} - {track.title}; the source may be unavailable.")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Review possible matches")
        dialog.geometry("900x550")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text=f"Your song: {track.artist} — {track.title} | {track.album} | {track.duration} seconds",
            wraplength=850,
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text=(
                "Versions can have different lyrics. Title and artist shown are search terms, not verified metadata."
                if alternatives[0].source != "LRCLIB"
                else "Versions can have different lyrics. Compare the title, album and duration before approving."
            ),
            wraplength=850,
        ).pack(anchor="w", pady=6)
        candidates = ttk.Treeview(
            frame, columns=("title", "artist", "album", "duration", "id"), show="headings", selectmode="browse"
        )
        for column, heading, width in (
            ("title", "Title", 230), ("artist", "Artist", 160), ("album", "Album", 240),
            ("duration", "Seconds", 80), ("id", "Source", 100),
        ):
            candidates.heading(column, text=heading)
            candidates.column(column, width=width)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=candidates.yview)
        candidates.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        candidates.pack(fill="both", expand=True)
        for candidate_index, candidate in enumerate(alternatives):
            candidates.insert("", "end", iid=str(candidate_index), values=(
                candidate.title, candidate.artist, candidate.album,
                f"{candidate.duration:g}" if candidate.duration is not None else "Unknown",
                f"{candidate.source} {candidate.record_id}" if candidate.record_id is not None else candidate.source,
            ))

        ttk.Label(frame, text="Lyrics for the selected candidate:").pack(anchor="w", pady=(8, 0))
        lyrics_preview = tk.Text(frame, height=6, wrap="word", state="disabled")
        lyrics_preview.pack(fill="x")

        def show_lyrics(_event: tk.Event) -> None:
            selection = candidates.selection()
            lyrics_preview.configure(state="normal")
            lyrics_preview.delete("1.0", "end")
            if selection:
                lyrics_preview.insert("1.0", alternatives[int(selection[0])].lyrics)
            lyrics_preview.configure(state="disabled")

        candidates.bind("<<TreeviewSelect>>", show_lyrics)

        def approve() -> None:
            selection = candidates.selection()
            if not selection:
                messagebox.showinfo("Select a match", "Choose a possible match first.", parent=dialog)
                return
            candidate = alternatives[int(selection[0])]
            self.preview[index] = Preview(
                track, candidate.lyrics,
                f"Approved alternative: {candidate.title} ({candidate.source})",
            )
            logging.info(
                "Approved %s alternative %s for %s - %s",
                candidate.source, candidate.record_id, track.artist, track.title
            )
            dialog.destroy()
            self.show_results(self.preview)
            self.status.set("Alternative approved for preview. No lyrics have been changed.")
            self.update_buttons()
            self.start_apply(index)

        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(actions, text="Use Selected Match", command=approve).pack(side="right", padx=8)

    def show_wikisource_review(self, index: int) -> None:
        track = self.preview[index].track
        if track.duration is None or not 1 <= track.duration <= 3600:
            messagebox.showerror("Cannot use lyrics", "This song needs a valid duration in Music.")
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Review Wikisource")
        dialog.geometry("800x500")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"Your song: {track.artist} — {track.title}", wraplength=750).pack(anchor="w")
        ttk.Label(
            frame,
            text="Open Wikisource, find the correct song, check its rights, and paste the lyrics below.",
            wraplength=750,
        ).pack(anchor="w", pady=6)
        query = urllib.parse.urlencode({"search": simplified_title(track.title), "title": "Special:Search"})

        def open_search() -> None:
            try:
                opened = webbrowser.open(f"https://en.wikisource.org/w/index.php?{query}")
            except (webbrowser.Error, OSError) as error:
                messagebox.showerror("Browser unavailable", f"Could not open Wikisource: {error}", parent=dialog)
                return
            if not opened:
                messagebox.showerror("Browser unavailable", "Could not open Wikisource.", parent=dialog)

        ttk.Button(frame, text="Open Wikisource Search", command=open_search).pack(anchor="w")
        lyrics = tk.Text(frame, wrap="word")
        lyrics.pack(fill="both", expand=True, pady=8)

        def approve() -> None:
            text = lyrics.get("1.0", "end-1c")
            if not text.strip() or "\x00" in text:
                messagebox.showerror("No lyrics", "Paste valid lyrics before approving.", parent=dialog)
                return
            self.preview[index] = Preview(track, text, "Approved alternative: Wikisource (manual)")
            logging.info("Approved manual Wikisource lyrics for %s - %s", track.artist, track.title)
            dialog.destroy()
            self.show_results(self.preview)
            self.status.set("Alternative approved for preview. No lyrics have been changed.")
            self.update_buttons()
            self.start_apply(index)

        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(actions, text="Use These Lyrics", command=approve).pack(side="right", padx=8)

    def start_apply(self, index: int | None = None) -> None:
        candidates = self.preview if index is None else [self.preview[index]]
        matches = [item for item in candidates if item.lyrics is not None]
        if not matches:
            return
        if not messagebox.askyesno(
            "Add lyrics",
            f"Add lyrics to {len(matches)} previewed songs?\n\n"
            "Back up your Music library and music files first. Existing lyrics will not be overwritten.",
        ):
            return
        self.status.set(f"Adding lyrics to {len(matches)} songs...")
        if index is None:
            self.preview = []
            self.show_selected_lyrics()

        def apply_tracks() -> WorkResult:
            results: list[Preview] = []
            for position, item in enumerate(matches):
                if self.cancel_event.is_set():
                    return WorkResult(previews=results, cancelled=True, apply_index=index)
                assert item.lyrics is not None
                try:
                    result = set_lyrics_if_empty(item.track, item.lyrics, target_artist="")
                except (AppleScriptError, OSError) as error:
                    status = f"Error: {error}"
                    logging.error("Update failed for %s - %s: %s", item.track.artist, item.track.title, error)
                else:
                    status = "Not saved by Music" if result == "NOT_SAVED" else result
                    logging.info("%s: %s - %s", result, item.track.artist, item.track.title)
                results.append(Preview(item.track, None, status))
                self.progress.put(f"Adding lyrics: {position + 1} of {len(matches)} songs")
            return WorkResult(previews=results, apply_index=index)

        self.start_worker("apply", apply_tracks)

    def poll_events(self) -> None:
        while True:
            try:
                progress = self.progress.get_nowait()
            except queue.Empty:
                break
            self.status.set(progress)
        if self.future is not None and self.future.done():
            future = self.future
            self.future = None
            self.set_busy(False)
            error = future.exception()
            if error is not None:
                message = f"{self.operation} failed: {error}"
                logging.error(message, exc_info=(type(error), error, error.__traceback__))
                self.status.set(message)
                messagebox.showerror("Music Lyrics Manager", message)
            elif self.operation == "load":
                result = future.result()
                if result.tracks is None:
                    raise RuntimeError("Library scan returned no result.")
                self.populate_library(result.tracks)
            elif self.operation == "preview":
                result = future.result()
                if result.previews is None:
                    raise RuntimeError("Lyrics preview returned no result.")
                self.show_results(result.previews)
                if result.cancelled:
                    self.preview = []
                    self.status.set("Preview stopped. No lyrics have been changed; preview again to apply.")
                else:
                    self.preview = result.previews
                    count = sum(item.lyrics is not None for item in self.preview)
                    self.status.set(
                        f"Preview complete: {count} matches. Select a result to see its lyrics, "
                        "or a skipped song to find alternatives."
                    )
            elif self.operation == "alternatives":
                result = future.result()
                if result.cancelled:
                    self.status.set("Alternative search stopped. No lyrics have been changed.")
                elif result.alternatives is None or self.review_index is None:
                    raise RuntimeError("Alternative search returned no result.")
                else:
                    self.show_alternatives(self.review_index, result.alternatives)
            elif self.operation == "transcription":
                result = future.result()
                if result.transcript is None or result.transcript_track is None:
                    raise RuntimeError("Transcription returned no result.")
                self.status.set("Review and edit the transcription; no lyrics have been changed.")
                self.show_transcription_review(result.transcript_track, result.transcript)
            elif self.operation == "apply":
                result = future.result()
                if result.previews is None:
                    raise RuntimeError("Lyrics update returned no result.")
                updated_ids = {
                    item.track.persistent_id for item in result.previews if item.status == "UPDATED"
                }
                self.update_saved_tracks(updated_ids)
                if result.apply_index is None:
                    self.show_results(result.previews)
                    self.preview = []
                else:
                    if result.previews:
                        item = result.previews[0]
                        if item.status == "UPDATED":
                            item = replace(item, track=replace(item.track, lyrics_state="present", lyrics_error=""))
                        self.preview[result.apply_index] = item
                    self.show_results(self.preview)
                count = len(updated_ids)
                action = "Stopped" if result.cancelled else "Finished"
                self.status.set(f"{action}: {count} songs updated.")
            self.update_buttons()
        self.root.after(100, self.poll_events)

    def close(self) -> None:
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is still running. Wait for it to finish before closing.")
            return
        self.executor.shutdown(wait=False)
        self.lyrica_server.stop()
        self.root.destroy()


def main() -> None:
    configure_logging()
    root = tk.Tk()
    LyricsWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
