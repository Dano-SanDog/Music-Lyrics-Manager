# Music Lyrics Manager

A macOS tool that finds Apple Music tracks missing lyrics and can add reviewed lyrics from online sources or local text files.

Only use lyrics you have permission to use. LRCLIB is a third-party online service; no paid AI service is needed.

## Safety

- Running without `--apply` is a preview; it does not edit Apple Music.
- `--apply` is required to write lyrics.
- The tool checks each track again immediately before writing and skips it if lyrics are present or track details have changed.
- The window excludes videos and digital booklets and searches only selected tracks without lyrics. The original terminal commands remain limited to Robin Trower file tracks.
- It sets only the track's lyrics property through Apple Music. It does not edit playlists, ratings, artwork, or play counts.
- Automatic LRCLIB matches must have the same title, artist and album (ignoring case), and a duration within two seconds. When LRCLIB marks an exact match as instrumental, the app previews `instrumental` as its lyrics; other records without plain lyrics are skipped.
- Alternative versions can be searched and approved individually in the window. Their album and duration can differ, so review them carefully; saving requires confirmation.
- lyrics.ovh and Lyrica results do not independently verify the song's album or duration; they always require individual review.
- Songs without a duration remain visible but are skipped because a safe match cannot be verified.
- Music may reject or fail to retain lyric changes for some cloud-only or streaming tracks; these are reported rather than marked as updated. Save verification accounts for Music changing line endings.
- Tracks whose lyric status Music cannot read are shown as unavailable and are not searched or written.
- Local files are matched by artist and title. Ambiguous matches are skipped rather than guessed.
- Runs are recorded in `music_lyrics.log`.

## Use the selection window

1. In the VS Code terminal, run:

   ```bash
   python gui.py
   ```

2. Click **Load Library**. Music's tracks appear, grouped by album artist and album, with a lyrics-status column; videos and digital booklets are excluded. Click **Show Missing Lyrics** to filter the list to tracks missing lyrics; click **Show All Songs** to restore the full list. Metadata is loaded in batches, while each track's identity and lyrics are checked individually. If Music returns an inconsistent library or the library changes during loading, the load fails rather than showing potentially mismatched tracks; try loading again.
3. Expand an artist or album and click songs or albums, or click **Select Entire Library**. When filtered, **Select Visible Songs** selects only the missing-lyrics tracks. Hold the Command key to select multiple items.
4. Click **Preview Lyrics**. Only selected songs missing lyrics are searched; songs with existing or unavailable lyrics are skipped. This sends the searched songs' titles, artists, albums and durations to LRCLIB, but does not change Music. Select a matched row in **Preview / results** to read its lyrics below the results; scroll to see the full text.
5. To look for a different version of a skipped song, select its result row, choose a source beside **Find Alternatives for Selected Song**, and click the button. The search omits parenthesized text and common version suffixes such as `- Live` or `Long Version`. Review each candidate's lyrics carefully before approving. Live and alternate versions can have different lyrics. After backing up your Music library and files, select the match and confirm to save that song. If you decline, the approved lyrics remain in the preview. Repeat for other songs as needed.
6. Review the remaining results. Click **Add Previewed Lyrics** and confirm to apply the remaining exact matches and individually approved alternatives. Once Music confirms a save, the song's library status changes to **Already present**; it disappears from the missing-lyrics filter. If you change the library selection, preview again.

For an instrumental LRCLIB did not identify, select one song marked **Missing** and click **Mark Instrumental**. Confirm the prompt to add `instrumental` to its lyrics. If you decline, it stays in the preview for later. The song needs a known duration, and existing lyrics are never overwritten.

**Sources:** LRCLIB returns at most 20 search results. lyrics.ovh and Lyrica return an unverified possible match, rather than reliable album and duration metadata. Lyrica runs locally and searches Lrcmux, YouTube Music, NetEase and Megalobiz; LyricsGenius and Genius are not used in Lyrica searches. Lyrica may cache searches and results locally. The lyrics.ovh service chooses its own upstream sources. When using Wikisource, open its search, find and check the correct work and its rights, then paste the text into the review window.

Searches send song titles and artists to the selected service and its upstream providers. Only use lyrics you have permission to use; free software and free API access do not grant rights to the lyrics. The **Stop** button stops a preview or update after the current song; songs already updated remain changed. It may take several minutes to scan a large library.

### Transcribe a local song

On an Apple Silicon Mac, install the optional transcription dependencies into the project's virtual environment:

```bash
python -m pip install -r requirements-transcription.txt
```

1. Start the window with `python gui.py` and click **Load Library**.
2. Select exactly one song marked **Missing**, then click **Transcribe Song**. The song must be a local file track with a known duration. The first run downloads the Whisper small model from Hugging Face; transcription runs locally and does not upload the audio.
3. Listen to the song and correct the draft in the review window. Sentences are placed on separate lines where Whisper supplies punctuation; otherwise, the app may use Whisper's segment breaks. Whisper is designed for speech and can miss or invent words in music, including instrumentals.
4. Back up your Music library and files, then click **Use These Lyrics** and confirm the prompt to add them. Existing lyrics are never overwritten. If you decline, the reviewed text remains in the preview and you can use **Add Previewed Lyrics** later.

Transcription can take several minutes and cannot be stopped with the **Stop** button once started. If the file, track details or lyrics change during transcription, the draft is rejected; reload the library and try again. The model stays in the Hugging Face cache for later use. Only transcribe material you have permission to use.

### Set up Lyrica on another Mac

Lyrica is installed separately under `~/Library/Application Support/Music Lyrics Manager/Lyrica`. The app starts it on a local-only port when needed and stops it on exit. To install the tested revision without LyricsGenius:

```bash
APP_DIR="$(pwd)"
mkdir -p "$HOME/Library/Application Support/Music Lyrics Manager"
cd "$HOME/Library/Application Support/Music Lyrics Manager"
git clone https://github.com/Wilooper/Lyrica.git
cd Lyrica
git checkout --detach 1503e0008c804a31f8db8f3a7b9197c74f1cd609
git apply "$APP_DIR/lyrica-lrcmux.patch"
python3 -m venv .venv
sed '/^lyricsgenius==/d' requirements.txt > requirements-no-lyricsgenius.txt
.venv/bin/python -m pip install -r requirements-no-lyricsgenius.txt
```

Startup errors are recorded in `music-lyrics-manager.log` inside the Lyrica folder.

## Search LRCLIB

1. In the VS Code terminal, preview the matches:

   ```bash
   python main.py --lrclib
   ```

   This sends each track's title, artist, album and duration to LRCLIB. The preview does not edit Music.
2. If the preview is satisfactory, run:

   ```bash
   python main.py --lrclib --apply
   ```

   This searches LRCLIB again, so availability may have changed since the preview. Only tracks that still match and have no existing lyrics are updated. Exact matches marked as instrumental by LRCLIB receive `instrumental` as their lyrics.

The tool only sets Music's lyrics property; it does not remove or reimport tracks. Back up your Music library and music files before applying changes. To see the scan without contacting LRCLIB, run `python main.py`.

## Use local lyrics

1. Make a folder of UTF-8 text files, one per song. Name each file `Artist - Title.txt`.
2. Preview which files match:

   ```bash
   python main.py --lyrics-dir ./lyrics
   ```

3. If the preview is correct, explicitly apply the matching lyrics:

   ```bash
   python main.py --lyrics-dir ./lyrics --apply
   ```

The `lyrics` folder can be elsewhere; pass its path to `--lyrics-dir`. On the first run, macOS may ask permission for the app running the script to control Music.

## Tests

Run the tests without connecting to Apple Music:

```bash
python -m unittest discover -s tests
```
