# Music Lyrics Manager

A macOS tool that finds Apple Music tracks missing lyrics and can add matching lyrics from LRCLIB or local text files.

Only use lyrics you have permission to use. LRCLIB is a third-party online service; no paid AI service is needed.

## Safety

- Running without `--apply` is a preview; it does not edit Apple Music.
- `--apply` is required to write lyrics.
- The tool checks each track again immediately before writing and skips it if lyrics are present or track details have changed.
- The window can select missing-lyrics songs, albums, or the whole library. The original terminal commands remain limited to Robin Trower.
- It sets only the track's lyrics property through Apple Music. It does not edit playlists, ratings, artwork, or play counts.
- Automatic LRCLIB matches must have the same title, artist and album (ignoring case), and a duration within two seconds. Instrumentals and records without plain lyrics are skipped.
- Alternative versions can be searched and approved individually in the window. Their album and duration can differ, so review them carefully; approval does not write lyrics.
- Songs without a duration remain visible but are skipped because a safe match cannot be verified.
- Local files are matched by artist and title. Ambiguous matches are skipped rather than guessed.
- Runs are recorded in `music_lyrics.log`.

## Use the selection window

1. In the VS Code terminal, run:

   ```bash
   python gui.py
   ```

2. Click **Load Library**. Only songs without lyrics appear, grouped by album artist and album.
3. Expand an artist or album and click songs or albums, or click **Select Entire Library**. Hold the Command key to select multiple items.
4. Click **Preview Lyrics**. This sends the selected songs' titles, artists, albums and durations to LRCLIB, but does not change Music.
5. To look for a different version of a skipped song, select its result row and click **Find Alternatives for Selected Song**. The search omits parenthesized text and common version suffixes such as `- Live` or `Long Version`. Select a candidate to inspect its lyrics, and approve it only if its title, artist, album, duration and lyrics look right. Live and alternate versions can have different lyrics. Repeat for other songs as needed.
6. Review the results. After backing up your Music library and files, click **Add Previewed Lyrics** and confirm. Only exact matches and alternatives you individually approved from that preview are applied. If you change the library selection, preview again.

Alternative searches use LRCLIB, not another provider. LRCLIB returns at most 20 search results, so an unavailable result is not proof that no other version exists. The **Stop** button stops a preview or update after the current song; songs already updated remain changed. The window only scans Music's file tracks; cloud-only and streaming tracks are not included. It may take time to scan large libraries.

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

   This searches LRCLIB again, so availability may have changed since the preview. Only tracks that still match and have no existing lyrics are updated.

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
