"""Which files survive deduplication, as SQL fragments shared by later phases."""

from __future__ import annotations

# A file is kept unless another copy was chosen as the keeper of its exact
# duplicate group, or the user marked it "discard" among similar photos.
KEPT = """
    f.missing = 0
    AND (f.full_hash IS NULL OR NOT EXISTS (
        SELECT 1 FROM duplicate_resolutions r WHERE r.full_hash = f.full_hash AND r.keeper_file_id != f.id))
    AND NOT EXISTS (SELECT 1 FROM similar_decisions s WHERE s.file_id = f.id AND s.decision = 'discard')
"""

# Photos and videos from a camera or phone: the Galeria Pessoal criterion.
FROM_CAMERA = "(f.media_kind IN ('image', 'raw', 'video') AND (f.camera_make IS NOT NULL OR f.camera_model IS NOT NULL))"

# Effective date: EXIF, else a date the user confirmed (day precision only for the gallery).
EFFECTIVE_DATE = """
    COALESCE(f.capture_date,
             (SELECT d.value FROM date_inferences d
              WHERE d.file_id = f.id AND d.status = 'confirmed' AND d.precision = 'day'))
"""
