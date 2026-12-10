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
# optional: CHAPTERS_PATH_MAP=/media/videos=~/jelly/videos,/media/other=~/jelly/videos-other,/media/supercuts=~/jelly/supercuts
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

# Tag supercuts

`python3 -m contenttags_chapters.supercuts` builds one video per tag and per tag set, `~/jelly/supercuts/<key>.mp4`,
that plays every tagged stretch back to back, and syncs the **Tag Supercuts** library in Jellyfin.

- **Which supercuts:** one per single tag (`chase.mp4`), plus one per multi-tag set that some moment has
  exactly (`action+chase.mp4`: tags sorted, joined with `+`; the video's title is `action + chase`).
- **What's in one ("contains"):** every moment whose tags include all of the set's tags, decided per moment.
  `chase.mp4` holds every chase moment whatever else it carries; a moment tagged only `a` next to one tagged
  only `b` doesn't make an `a+b` clip.
- A set whose file name would be over 200 bytes is reported as failed before anything is encoded.

- A clip runs from the source video's chapter for the moment (5 s before it) to the start of that video's next
  chapter, or to its end. Clips are ordered by source name, then time. Each clip is a chapter in the supercut,
  named `<source> <h:mm:ss>` after the set's earliest moment in it.
- Clips are re-encoded to 1920×1080, 30 fps, H.264 (NVENC on the GPU), AAC 48 kHz stereo, then joined
  without re-encoding. Each supercut is built and checked in the scratch folder, then swapped in
  (mode 0644, the folder's SELinux label).
- **Every run rebuilds every set.** A tag or set no moment carries any more loses its supercut. Only files carrying the
  tool's `content_tags_supercut=1` tag are ever replaced or removed; anything else in the folder is left alone.
- **A source that can't be read** (file missing on disk, outside the library folders, probe fails, no audio)
  fails every set using it: their old supercuts stay, and nothing is removed during that run.
- Moments on videos Jellyfin no longer has count as untagged (the Tags tab hides them, so they can't be
  untagged by hand); the run says how many it ignored.
- Moments tagged inside a supercut are ignored here and by the chapter tool.
- Never runs at the same time as the chapter tool (shared lock).

## Setup (once)

- Folder `~/jelly/supercuts`, mounted with `Volume=%h/jelly/supercuts:/media/supercuts:ro,z` in the quadlet
  (restart the server so `:z` labels it `container_file_t`).
- A Jellyfin library **Tag Supercuts**, type *Home videos and photos*, on `/media/supercuts`.
- Settings: `SUPERCUTS_DIR` (default `~/jelly/supercuts`); the default `CHAPTERS_PATH_MAP` already includes
  `/media/supercuts=~/jelly/supercuts`. The scratch folder must be on the same filesystem as the supercuts folder.

## Running

```bash
python3 -m contenttags_chapters.supercuts --dry-run       # each tag's and set's clips and length; nothing written
python3 -m contenttags_chapters.supercuts --only explosion  # one tag; removes nothing
python3 -m contenttags_chapters.supercuts --only "chase+action"  # one set (any order); removes nothing
python3 -m contenttags_chapters.supercuts                 # rebuild all, remove stale, sync Jellyfin
```

`--no-refresh` skips the Jellyfin sync. `--cpu` encodes with libx264 when the GPU isn't usable (much slower);
without it, an unusable NVENC stops the run before anything is written. After writing, the tool scans the
library, waits up to 2 minutes for it to list every rewritten file and drop every removed one, then re-reads
each rewritten video (FullRefresh) so its chapters are current. If the wait times out, the videos it does
list are still re-read. Avoid tag names Jellyfin treats as extras or parts (`*_sample`, `*_trailer`, `*_part1`, …):
their supercuts never show up.

Statuses: `rewritten`, `would write`, `removed`, `would remove`, `left alone` (not ours), `failed`.
Exit code 0 means nothing failed; 1 means a supercut failed or the sync failed; 2 means `--only` matched no tag or set.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```
