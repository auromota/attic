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
| 3 | Organization rules, events, AI classification | planned |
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
  reports.py     aggregates for CLI and dashboard
  cli.py         command line
  web/           FastAPI dashboard
tests/
```
