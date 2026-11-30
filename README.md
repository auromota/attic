# Attic

Catalog every file across many drives, find duplicates, and (in later phases) organize,
compress and consolidate everything before uploading it to Sync.

Full specification: `docs/SPEC.md` (Portuguese). Handoff notes: `docs/HANDOFF.md`. Windows test checklist: `docs/WINDOWS-VALIDATION.md`.

## Status

| Phase | What | State |
| --- | --- | --- |
| 1 | Inventory (catalog of every drive) | done |
| 2 | Exact duplicates + keeper choice | done |
| 2b | Duplicate folders, near-duplicate photos, RAW+JPEG pairs, thumbnails | done (not yet run on Windows) |
| 3 | Organization plan: gallery, events, inferred dates, rules, folder keywords | done except the AI (needs the PC) |
| 4 | Selective AV1 encoding (NVENC) | done; preset to be chosen on the PC |
| 5 | Consolidation and Sync upload | done (not yet run on Windows) |

## Safety rules

- Scanning is **read-only**: nothing is ever written to a source drive.
- Nothing is deleted. Choosing a "keeper" only records a decision in the catalog.
- The catalog (`catalog.db`) is the single source of truth. Back it up.

## Setup (Windows)

1. Install Python 3.12+ from python.org (tick "Add python.exe to PATH").
2. Install ExifTool: download the Windows executable from https://exiftool.org,
   rename `exiftool(-k).exe` to `exiftool.exe` and put it in a folder on your PATH
   (keep the `exiftool_files` folder next to it).
3. Install ffmpeg (video thumbnails now, AV1 later): `winget install Gyan.FFmpeg`.
4. In this folder:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,heic]"   # heic: iPhone photos
```

## Usage

Plug in a drive (say it shows up as `E:`) and give it a name you will recognize:

```powershell
attic register "HD Seagate azul" E:\
attic scan "HD Seagate azul"        # read-only inventory; Ctrl+C is safe, re-run to resume
attic metadata                       # capture date, camera, GPS (needs ExifTool)
attic hash                           # hashes only files that could be duplicates
attic dupes                          # auto-picks keepers, biggest groups and duplicate folders
attic visual                         # thumbnails + perceptual hashes (reads every photo once)
attic similar                        # groups resized/recompressed versions of the same photo
attic pairs                          # RAW + JPEG of the same shot (after metadata)
attic rule add "Clientes/ACME" "Trabalho/ACME"   # your own rules win over guesses
attic plan                           # where every kept file goes (nothing is copied)

attic video probe                    # phase 4: codec, bitrate, HDR of every video
attic video mark "Galeria Pessoal/2019" compress   # or keep / later, on planned folders
attic encode test 123 456            # same videos with 3 NVENC presets, to choose one
attic config encode_preset nvenc-cq32
attic encode queue                   # queue videos marked "compress"
attic encode run                     # encode (Ctrl+C is safe); approve in the dashboard

attic config sync_dir "C:\Users\you\Sync"         # phase 5
attic sync next --max-gb 200         # plan the next batch (whole folders, e.g. Galeria Pessoal/2019)
attic sync copy                      # copy + SHA-256 check into the Sync folder
attic sync uploaded 1                # after the Sync app finished uploading batch 1
attic sync drives                    # which old drives can be retired
attic discards                       # CSV of everything that stays on the old drives
attic report                         # totals
attic serve                          # dashboard at http://localhost:8765
```

Repeat `register` + `scan` for each drive. Drives are recognized by their serial number,
so a drive that comes back with a different letter is still found. `metadata` and `hash`
only work on drives that are currently connected; the rest waits for the next time.

To review from another device on your network (e.g. the Mac): `attic serve --host 0.0.0.0`.

The catalog lives at `%USERPROFILE%\attic\catalog.db` by default.
Use `--db path\to\catalog.db` or the `ATTIC_DB` environment variable to change it.

## How duplicates are found

1. Files with a unique size cannot have a duplicate and are never read.
2. Same-size files get a partial hash (first + last 64 KB).
3. Only files that still collide are read in full (XXH3-128).

Keeper choice (editable in the dashboard): richest metadata, then the most descriptive
path (an event folder beats `Nova pasta (2)` or `backup`), then the oldest file.

**Duplicate folders:** a folder is reported when every file in it (subfolders included)
has an identical copy inside one other folder. Only the largest such folder is listed,
and one click in `/folders` moves all its keeper choices to the other side.

**Similar photos:** a 64-bit perceptual hash (pHash) per photo; versions that differ in at
most 6 bits are grouped (`attic similar --distance N` to change). The largest version is
suggested; the user confirms each group in `/similar`.

**RAW + JPEG:** same base name and same capture date (or same folder when a date is missing).
They are a pair, not duplicates, and later phases move them together.

Thumbnails are stored in a `thumbs` folder next to the catalog, so review works with the
drives disconnected.

## How the plan is built (phase 3)

`attic plan` proposes a destination for every kept file; nothing is copied. First match wins:

1. A user rule -> its target. Explicit rules win over every guess, camera photos included
   (e.g. work photos under `Clientes/X`).
2. Camera EXIF (make/model) -> `Galeria Pessoal/AAAA/MM - Mês/AAAA-MM-DD`, or the folder of a
   named event (`AAAA-MM-DD a DD - Nome`, in the month it started).
3. Received (WhatsApp, Telegram) or screenshot -> routed by the local AI label when there is one
   (discard, document, gallery day `Recebidas`...), else `_Triagem/Recebidas` or `_Triagem/Prints`.
4. Installers and temporary/cache folders -> `_Para Apagar` (suggested).
5. A folder name that says the area (Faculdade -> Estudos, Clientes -> Trabalho...).
6. Anything else -> `_Triagem/<drive>/<original folders>`.

Review in the dashboard: **Dates** (photos without EXIF date, confirmed a folder at a time),
**Events** (trips away from home and busy sessions of 40+ photos; name or reject) and **Plan**
(confirm batches; the gallery a month at a time). Phone videos store UTC: they are converted to
the time zone of their GPS position (`timezonefinder`, offline) or to `America/Sao_Paulo`.

## Phases 4 and 5

**AV1 (phase 4).** Nothing is compressed without approval. Folders of the planned structure
are marked compress / keep / later (a file follows its nearest marked folder). Encodes run
from a persistent queue with ffmpeg (`av1_nvenc` on the RTX; `libsvtav1` as a software
fallback), keep resolution, frame rate, every audio track (PCM becomes lossless ALAC),
10-bit and HLG/PQ color tags, and are checked (same duration, decodes from start to end).
ExifTool copies dates, GPS and camera tags back; the file date is kept. Each result is
approved after a before/after frame comparison in **Videos**. Known limits: HDR10 mastering
metadata and Dolby Vision layers are not carried over; GoPro telemetry tracks are dropped.

**Sync (phase 5).** Sync has no API, so Attic copies into the Sync app's folder and the app
uploads. Batches are whole planned folders up to a size limit; a new batch waits until the
previous one is marked uploaded. Files go through a staging folder next to the Sync folder
(same disk, so the Sync app never sees half-written files) and are checked with SHA-256
(computed while reading the source and again from the copy). Copied: confirmed proposals,
plus everything in `_Triagem`. Never copied: `_Para Apagar` (only a CSV list; those files
stay on the old drives), redundant duplicates, and originals of approved AV1 videos.
Every operation is in `move_log`; `attic sync undo` moves copies out of the Sync folder
into the work folder, and `attic sync relocate` follows later plan changes. Nothing is deleted.

## Development

```powershell
pytest
```

Layout:

```
attic/
  db.py          catalog schema
  volumes.py     drive identity (Windows serial number)
  scanner.py     read-only inventory
  metadata.py    ExifTool integration
  hashing.py     size -> partial -> full hash funnel
  duplicates.py  groups and keeper scoring
  folders.py     folders whose whole content exists elsewhere
  visual.py      thumbnails and perceptual hashes
  similar.py     near-duplicate photo groups and decisions
  pairs.py       RAW + JPEG pairing
  timezones.py   UTC -> local time for phone videos
  dates.py       date inference for files without EXIF date
  events.py      trip / busy-day suggestions and event folder names
  selection.py   SQL for "kept" files and the gallery criterion
  ai.py          contract for the local CLIP classifier (labels and routes)
  rules.py       user rule matching (applied before everything else)
  plan.py        destination proposals, batch confirmation
  settings.py    sync_dir, work_dir, encode_preset (stored in the catalog)
  video.py       ffprobe, savings estimate, compression marks
  encode.py      AV1 queue, checks, metadata restore, approval
  consolidate.py batches, verified copy into Sync, undo, relocate, drive report, discard list
  reports.py     aggregates for CLI and dashboard
  cli.py         command line
  web/           FastAPI dashboard
tests/
```
