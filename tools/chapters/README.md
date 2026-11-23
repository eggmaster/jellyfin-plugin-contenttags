# Chapters from tagged moments

Writes each tagged video's moments into its MP4 file as chapters, then asks Jellyfin to re-read
exactly those videos. Players then show chapter ticks on the scrub bar and next/previous-chapter
buttons that jump to just before each tagged moment.

- Every video with at least one moment gets a **Start** chapter at 0:00, plus one chapter per moment
  starting 5 s early, named after its tags (`beach, kiss`). Moments under 1 s apart share a chapter.
- Streams are copied, never re-encoded. The new file is written to a scratch folder, checked
  (duration, streams, packet counts, chapters), then swapped in atomically.
  Data tracks (e.g. old RTP hint tracks) are not carried over.
- The new file gets the old one's permissions and SELinux label, and is synced to disk before the swap.
  Only one writing run at a time (lock file in the scratch folder).
- The refresh re-reads the file (chapters included); Jellyfin drops that video's trickplay images and
  media segments when a file changes, and its scheduled tasks rebuild them.
- Files the tool wrote carry a `content_tags_chapters=1` tag, so reruns only rewrite what changed.

## Settings

`~/keys/jellyfin-api.env` (keep it private, `chmod 600`):

```
JELLYFIN_URL=http://127.0.0.1:8096
JELLYFIN_API_KEY=<key from Dashboard → API Keys>
# optional: CHAPTERS_PATH_MAP=/media/videos=~/jelly/videos,/media/other=~/jelly/videos-other
# optional: CHAPTERS_DB=~/jelly/config/data/contenttags/contenttags.db  CHAPTERS_TMP=~/jelly/.chapters-tmp
```

The scratch folder must be on the same filesystem as the videos.

## Running

From this folder (needs Python 3.12+, `ffmpeg` and `ffprobe`):

```bash
python3 -m contenttags_chapters --dry-run          # show what each video would get; change nothing
python3 -m contenttags_chapters --only "Some file.mp4"   # one video (file name or Jellyfin item id)
python3 -m contenttags_chapters                    # everything
```

`--no-refresh` rewrites without telling Jellyfin. Afterwards use the video's *Refresh metadata → Search for
missing metadata*; a plain library scan does **not** re-read the chapters. Exit code 0 means
nothing failed; 1 means a video failed or a refresh failed; 2 means `--only` matched nothing.

- **skipped: has chapters this tool didn't write** — the file already had chapters without the
  tool's tag. It's never overwritten.
- **Deleting a video's last moment leaves its chapters in place.** The tool only visits videos that
  have moments; tag the video again and the next run rewrites them.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```
