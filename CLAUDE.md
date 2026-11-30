# Project notes for Claude Code

Personal tool to catalog, deduplicate, organize and compress files from many old drives
(6–9 TB after dedup) before uploading to Sync. Runs on Windows with an RTX 5060 Ti.
Full specification: `docs/SPEC.md` (Portuguese). Handoff notes: `docs/HANDOFF.md`. Windows test checklist: `docs/WINDOWS-VALIDATION.md`.

## Conventions

- All code, identifiers, comments, CLI and UI text in English.
- Never commit or stage files unless explicitly asked.
- Python 3.11+, standard library first; dependencies listed in `pyproject.toml`.
- Run `pytest` after every change.

## Non-negotiable safety rules

- Never write to a source drive. Scanning, hashing and metadata reads are read-only.
- Never delete files. Discards are moved to a `_Para Apagar` area later; emptying it is manual.
- Every move must be logged (volume, original path, hash) so it can be undone.
- A copy is only trusted after its hash is verified.
- Automation suggests; the user confirms (in batches where possible).

## Next steps

1. Validate phases 1–2 against real drives (ExifTool on PATH, serial detection, long paths).
2. Near-duplicate photos (perceptual hash) and RAW+JPEG pairing.
3. Phase 3: organization rules, event grouping, local CLIP classification on the GPU.
4. Phase 4: selective AV1 encoding with NVENC, metadata restored with ExifTool.
5. Phase 5: staged copy into the Sync folder with hash verification.
