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
| 4 | Selective AV1 encoding (NVENC) | planned |
| 5 | Consolidation and Sync upload | planned |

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
  reports.py     aggregates for CLI and dashboard
  cli.py         command line
  web/           FastAPI dashboard
tests/
```
