from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from tkinter import messagebox, ttk
from typing import Callable

from main import (
    Alternative,
    AppleScriptError,
    LyricsServiceError,
    RateLimitError,
    Track,
    configure_logging,
    fetch_lrclib_lyrics,
    find_lrclib_alternatives,
    scan_missing_tracks,
    set_lyrics_if_empty,
)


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
    cancelled: bool = False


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
        self.preview: list[Preview] = []
        self.progress: queue.Queue[str] = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future: Future[WorkResult] | None = None
        self.operation = ""
        self.review_index: int | None = None
        self.cancel_event = threading.Event()
        self.busy = False

        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Select songs or albums missing lyrics", font=("", 16, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text="Expand an artist or album to select it. Hold Command to select multiple items.",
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
        self.preview_button = ttk.Button(buttons, text="Preview Lyrics", command=self.start_preview)
        self.preview_button.pack(side="left")
        self.apply_button = ttk.Button(buttons, text="Add Previewed Lyrics", command=self.start_apply)
        self.apply_button.pack(side="left", padx=6)
        self.cancel_button = ttk.Button(buttons, text="Stop", command=self.cancel)
        self.cancel_button.pack(side="left")

        self.status = tk.StringVar(value="Click Load Library to find songs without lyrics.")
        ttk.Label(frame, textvariable=self.status, wraplength=950).pack(anchor="w", pady=8)

        panes = ttk.Panedwindow(frame, orient="vertical")
        panes.pack(fill="both", expand=True)
        library_frame = ttk.Frame(panes)
        result_frame = ttk.Frame(panes)
        panes.add(library_frame, weight=3)
        panes.add(result_frame, weight=2)

        ttk.Label(library_frame, text="Library: artists, albums and songs without lyrics").pack(anchor="w")
        self.tree = ttk.Treeview(library_frame, columns=("artist", "album"), selectmode="extended")
        self.tree.heading("#0", text="Artist / Album / Song")
        self.tree.heading("artist", text="Song artist")
        self.tree.heading("album", text="Album")
        self.tree.column("#0", width=400)
        self.tree.column("artist", width=200)
        self.tree.column("album", width=250)
        library_scroll = ttk.Scrollbar(library_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=library_scroll.set)
        library_scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)

        results_header = ttk.Frame(result_frame)
        results_header.pack(fill="x", pady=(8, 0))
        ttk.Label(results_header, text="Preview / results").pack(side="left")
        self.review_button = ttk.Button(
            results_header, text="Find Alternatives for Selected Song", command=self.start_alternatives
        )
        self.review_button.pack(side="right")
        self.results = ttk.Treeview(
            result_frame, columns=("song", "artist", "album", "status"), show="headings", selectmode="browse"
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
        self.results.bind("<<TreeviewSelect>>", lambda _event: self.update_buttons())
        self.update_buttons()
        root.after(100, self.poll_events)

    def update_buttons(self) -> None:
        self.load_button.configure(state="disabled" if self.busy else "normal")
        self.all_button.configure(state="normal" if self.tracks and not self.busy else "disabled")
        self.preview_button.configure(
            state="normal" if self.tree.selection() and not self.busy else "disabled"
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
        )
        self.review_button.configure(state="normal" if can_review else "disabled")

    def clear_preview(self) -> None:
        self.preview = []
        self.results.delete(*self.results.get_children())
        self.update_buttons()

    def selection_changed(self, _event: tk.Event) -> None:
        if not self.busy:
            self.clear_preview()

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
        self.status.set("Loading songs from Music. This may take a while for a large library...")
        self.start_worker("load", lambda: WorkResult(tracks=scan_missing_tracks("")))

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
        self.tree.delete(*self.tree.get_children())
        self.node_tracks.clear()
        artists: dict[str, str] = {}
        albums: dict[tuple[str, str], str] = {}
        for track in self.tracks:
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
            song_node = self.tree.insert(
                album_node, "end", text=track.title or "(Untitled)", values=(track.artist, track.album)
            )
            self.node_tracks[song_node] = {track.persistent_id}
            self.node_tracks[album_node].add(track.persistent_id)
            self.node_tracks[artist_node].add(track.persistent_id)
        self.status.set(f"Found {len(tracks)} songs without lyrics. Choose songs, albums, or the entire library.")

    def select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def start_preview(self) -> None:
        tracks = tracks_for_selection(self.tracks, self.node_tracks, self.tree.selection())
        if not tracks:
            messagebox.showinfo("No songs selected", "Select songs or albums first.")
            return
        self.clear_preview()
        self.status.set(f"Searching LRCLIB for {len(tracks)} selected songs. Please wait...")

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
                    status = "Match found" if lyrics is not None else f"Skipped: {reason}"
                    logging.info("Preview %s - %s: %s", track.artist, track.title, status)
                    results.append(Preview(track, lyrics, status))
                self.progress.put(f"Searching LRCLIB: {index + 1} of {len(tracks)} songs")
            return WorkResult(previews=results)

        self.start_worker("preview", preview_tracks)

    def show_results(self, results: list[Preview]) -> None:
        self.results.delete(*self.results.get_children())
        for index, item in enumerate(results):
            self.results.insert("", "end", iid=str(index), values=(
                item.track.title, item.track.artist, item.track.album, item.status
            ))

    def start_alternatives(self) -> None:
        selected = self.results.selection()
        if not selected or not selected[0].isdigit():
            return
        index = int(selected[0])
        if index >= len(self.preview) or self.preview[index].lyrics is not None:
            return
        track = self.preview[index].track
        self.review_index = index
        self.status.set(f"Looking for alternatives: {track.artist} - {track.title}")

        def find_alternatives() -> WorkResult:
            if self.cancel_event.wait(0.5):
                return WorkResult(cancelled=True)
            alternatives = find_lrclib_alternatives(track)
            if self.cancel_event.is_set():
                return WorkResult(cancelled=True)
            return WorkResult(alternatives=alternatives)

        self.start_worker("alternatives", find_alternatives)

    def show_alternatives(self, index: int, alternatives: list[Alternative]) -> None:
        track = self.preview[index].track
        if not alternatives:
            self.status.set(f"No alternatives found for {track.artist} - {track.title}.")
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
            text="Versions can have different lyrics. Compare the title, album and duration before approving.",
            wraplength=850,
        ).pack(anchor="w", pady=6)
        candidates = ttk.Treeview(
            frame, columns=("title", "artist", "album", "duration", "id"), show="headings", selectmode="browse"
        )
        for column, heading, width in (
            ("title", "Title", 230), ("artist", "Artist", 160), ("album", "Album", 240),
            ("duration", "Seconds", 80), ("id", "LRCLIB ID", 80),
        ):
            candidates.heading(column, text=heading)
            candidates.column(column, width=width)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=candidates.yview)
        candidates.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        candidates.pack(fill="both", expand=True)
        for candidate_index, candidate in enumerate(alternatives):
            candidates.insert("", "end", iid=str(candidate_index), values=(
                candidate.title, candidate.artist, candidate.album, f"{candidate.duration:g}", candidate.record_id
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
                f"Approved alternative: {candidate.title} ({candidate.album}, {candidate.duration:g}s; ID {candidate.record_id})",
            )
            logging.info(
                "Approved LRCLIB alternative %s for %s - %s", candidate.record_id, track.artist, track.title
            )
            dialog.destroy()
            self.show_results(self.preview)
            self.status.set("Alternative approved for preview. No lyrics have been changed.")
            self.update_buttons()

        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(actions, text="Use Selected Match", command=approve).pack(side="right", padx=8)

    def start_apply(self) -> None:
        matches = [item for item in self.preview if item.lyrics is not None]
        if not matches:
            return
        if not messagebox.askyesno(
            "Add lyrics",
            f"Add lyrics to {len(matches)} previewed songs?\n\n"
            "Back up your Music library and music files first. Existing lyrics will not be overwritten.",
        ):
            return
        self.status.set(f"Adding lyrics to {len(matches)} songs...")
        self.preview = []

        def apply_tracks() -> WorkResult:
            results: list[Preview] = []
            for index, item in enumerate(matches):
                if self.cancel_event.is_set():
                    return WorkResult(previews=results, cancelled=True)
                assert item.lyrics is not None
                try:
                    result = set_lyrics_if_empty(item.track, item.lyrics, target_artist="")
                except (AppleScriptError, OSError) as error:
                    status = f"Error: {error}"
                    logging.error("Update failed for %s - %s: %s", item.track.artist, item.track.title, error)
                else:
                    status = result
                    logging.info("%s: %s - %s", result, item.track.artist, item.track.title)
                results.append(Preview(item.track, None, status))
                self.progress.put(f"Adding lyrics: {index + 1} of {len(matches)} songs")
            return WorkResult(previews=results)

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
                        f"Preview complete: {count} matches. Select a skipped song to find alternatives."
                    )
            elif self.operation == "alternatives":
                result = future.result()
                if result.cancelled:
                    self.status.set("Alternative search stopped. No lyrics have been changed.")
                elif result.alternatives is None or self.review_index is None:
                    raise RuntimeError("Alternative search returned no result.")
                else:
                    self.show_alternatives(self.review_index, result.alternatives)
            elif self.operation == "apply":
                result = future.result()
                if result.previews is None:
                    raise RuntimeError("Lyrics update returned no result.")
                self.show_results(result.previews)
                self.preview = []
                count = sum(item.status == "UPDATED" for item in result.previews)
                action = "Stopped" if result.cancelled else "Finished"
                self.status.set(f"{action}: {count} songs updated. Reload the library to see remaining songs.")
            self.update_buttons()
        self.root.after(100, self.poll_events)

    def close(self) -> None:
        if self.busy:
            messagebox.showinfo("Please wait", "An operation is still running. Wait for it to finish before closing.")
            return
        self.executor.shutdown(wait=False)
        self.root.destroy()


def main() -> None:
    configure_logging()
    root = tk.Tk()
    LyricsWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
