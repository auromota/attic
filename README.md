# Attic

Catalog every file across many drives, find duplicates, and (in later phases) organize,
compress and consolidate everything before uploading it to Sync.

Full specification: `docs/SPEC.md` (Portuguese). Handoff notes: `docs/HANDOFF.md`. Windows test checklist: `docs/WINDOWS-VALIDATION.md`.

## Status

| Phase | What | State |
| --- | --- | --- |
| 1 | Inventory (catalog of every drive) | done |
| 2 | Exact duplicates + keeper choice | done |
| 2b | Near-duplicates (perceptual hash) | planned |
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
   rename `exiftool(-k).exe` to `exiftool.exe` and put it in a folder on your PATH.
3. In this folder:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Usage

Plug in a drive (say it shows up as `E:`) and give it a name you will recognize:

```powershell
attic register "HD Seagate azul" E:\
attic scan "HD Seagate azul"        # read-only inventory; Ctrl+C is safe, re-run to resume
attic metadata                       # capture date, camera, GPS (needs ExifTool)
attic hash                           # hashes only files that could be duplicates
attic dupes                          # auto-picks keepers, prints the biggest groups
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
  reports.py     aggregates for CLI and dashboard
  cli.py         command line
  web/           FastAPI dashboard
tests/
```
