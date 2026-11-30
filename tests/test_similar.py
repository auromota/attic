from __future__ import annotations

import itertools

import numpy as np
import pytest

from attic import db, hashing, scanner, similar, visual, volumes

from .images import save, scene


def brute_force(hashes, max_distance):
    return {
        (i, j)
        for i, j in itertools.combinations(range(len(hashes)), 2)
        if (int(hashes[i]) ^ int(hashes[j])).bit_count() <= max_distance
    }


@pytest.mark.parametrize("max_distance", [0, 3, 6, 10])
def test_indexed_search_finds_exactly_the_brute_force_pairs(max_distance):
    rng = np.random.default_rng(7)
    base = rng.integers(0, 2**63, size=150, dtype=np.uint64) * np.uint64(2) + rng.integers(0, 2, size=150, dtype=np.uint64)
    # Plant near copies: flip a few random bits.
    near = []
    for value in base[:60]:
        flipped = int(value)
        for bit in rng.choice(64, size=rng.integers(0, 12), replace=False):
            flipped ^= 1 << int(bit)
        near.append(flipped)
    hashes = np.concatenate([base, np.array(near, dtype=np.uint64)])
    assert similar.similar_pairs(hashes, max_distance) == brute_force(hashes, max_distance)


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path / "drive"
    save(scene(1), root / "Fotos/Floripa/IMG_0001.jpg", quality=92)            # original, 1200x800
    save(scene(1), root / "Backup/IMG_0001.jpg", quality=92)                    # exact copy of the original
    save(scene(1).resize((800, 533)), root / "WhatsApp/IMG-WA0001.jpg", quality=55)  # resized + recompressed
    save(scene(1).resize((300, 200)), root / "Thumbs/small.jpg", quality=70)
    save(scene(2), root / "Fotos/other.jpg", quality=92)                        # unrelated photo
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Drive", root)
    scanner.scan_volume(conn, volume, root)
    hashing.hash_candidates(conn)
    visual.process_pending(conn, tmp_path / "thumbs")
    yield conn
    conn.close()


def ids(conn):
    return {row["rel_path"]: row["id"] for row in conn.execute("SELECT id, rel_path FROM files")}


def test_versions_of_the_same_photo_form_one_group(catalog):
    assert similar.find_similar(catalog) == 1
    group = similar.list_groups(catalog)[0]
    paths = [v["file"]["rel_path"] for v in group["versions"]]
    # Exact copies collapse into one version; the largest version is suggested first.
    assert len(group["versions"]) == 3
    assert group["versions"][0]["copies"] == 2
    assert paths[0] == "Fotos/Floripa/IMG_0001.jpg"  # descriptive folder beats Backup/
    assert set(paths[1:]) == {"WhatsApp/IMG-WA0001.jpg", "Thumbs/small.jpg"}
    assert group["versions"][0]["pixels"] == 1200 * 800
    assert not group["decided"]
    assert similar.summary(catalog).groups == 1 and similar.summary(catalog).undecided == 1


def test_accepting_the_suggestion_marks_the_rest_for_discard(catalog):
    similar.find_similar(catalog)
    group = similar.list_groups(catalog)[0]
    similar.accept_suggestion(catalog, group["group_id"])
    decisions = dict(
        catalog.execute("SELECT f.rel_path, d.decision FROM similar_decisions d JOIN files f ON f.id = d.file_id")
    )
    assert decisions == {
        "Fotos/Floripa/IMG_0001.jpg": "keep",
        "Backup/IMG_0001.jpg": "keep",  # exact copy shares the decision; exact review picks one later
        "WhatsApp/IMG-WA0001.jpg": "discard",
        "Thumbs/small.jpg": "discard",
    }
    assert similar.get_group(catalog, group["group_id"])["decided"]
    assert similar.summary(catalog).undecided == 0
    assert similar.list_groups(catalog, undecided_only=True) == []


def test_not_duplicates_keeps_everything_and_survives_regrouping(catalog):
    similar.find_similar(catalog)
    group = similar.list_groups(catalog)[0]
    every = {v["file"]["id"] for v in group["versions"]}
    similar.decide(catalog, group["group_id"], every)
    similar.find_similar(catalog)  # recomputed groups keep per-file decisions
    group = similar.list_groups(catalog)[0]
    assert group["decided"] and {v["decision"] for v in group["versions"]} == {"keep"}


def test_decide_rejects_empty_or_foreign_choices(catalog):
    similar.find_similar(catalog)
    group = similar.list_groups(catalog)[0]
    with pytest.raises(ValueError):
        similar.decide(catalog, group["group_id"], set())
    with pytest.raises(ValueError):
        similar.decide(catalog, group["group_id"], {ids(catalog)["Fotos/other.jpg"]})


def test_distance_zero_only_groups_identical_hashes(catalog):
    assert similar.find_similar(catalog, max_distance=0) <= 1
    with pytest.raises(ValueError):
        similar.find_similar(catalog, max_distance=40)
