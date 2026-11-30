# Project notes for Claude Code

Personal tool to catalog, deduplicate, organize and compress files from many old drives
(6–9 TB after dedup) before uploading to Sync. Runs on Windows with an RTX 5060 Ti.
Full specification: `docs/SPEC.md` (Portuguese). Handoff notes: `docs/HANDOFF.md`. Windows test checklist: `docs/WINDOWS-VALIDATION.md`.

## Conventions

- All code, identifiers, comments, CLI and UI text in English.
- Never commit or stage files unless explicitly asked.
- Python 3.11+, standard library first; dependencies listed in `pyproject.toml`.
- Run `pytest` after every change.
- Schema changes go in `db.MIGRATIONS` (never edit a released migration).

## Non-negotiable safety rules

- Never write to a source drive. Scanning, hashing and metadata reads are read-only.
- Never delete files. Discards are moved to a `_Para Apagar` area later; emptying it is manual.
- Every move must be logged (volume, original path, hash) so it can be undone.
- A copy is only trusted after its hash is verified.
- Automation suggests; the user confirms (in batches where possible).

## Next steps

1. Validate phases 1–2b against real drives (`docs/WINDOWS-VALIDATION.md`).
2. Phase 3 remainder: `attic classify` with open_clip on the GPU (fills `ai_labels`, see `ai.py`);
   propose the internal subdivision of each area after the real inventory.
3. Phase 4 on the PC: run `attic encode test` on 3–4 real videos and choose the preset.
4. Phase 5 on the PC: choose the work disk and batch size; decide about the Sync Vault.
