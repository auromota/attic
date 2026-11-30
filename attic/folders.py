"""Whole folders that already exist somewhere else (backup of a backup).

A folder A is "covered" by a folder B when every file in A (including its
subfolders) has an identical copy, by full hash, somewhere inside B. When B
holds exactly the same content, A and B are "identical".

Only the largest covered folder is reported: if `Backup/Fotos` is covered, its
subfolders are not listed again. The search walks each volume from the root
and only descends into folders that are not covered.

A folder with any file whose content is unknown (no full hash because its
size is unique, a hash error, or a drive that was offline during hashing) is
never reported. Empty files are ignored.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import config
from .db import utc_now
from .duplicates import keeper_sort_key

Dir = tuple[int, str]  # (volume_id, rel_dir), '' is the volume root


def parent_dir(rel_dir: str) -> str | None:
    if rel_dir == "":
        return None
    return rel_dir.rpartition("/")[0]


def ancestors(directory: Dir) -> list[Dir]:
    """The folder itself and every folder above it, up to the volume root."""
    volume_id, rel_dir = directory
    result = [directory]
    while (rel_dir := parent_dir(rel_dir)) is not None:
        result.append((volume_id, rel_dir))
    return result


def is_inside(child: str, parent: str) -> bool:
    """True when `child` is `parent` or below it (both relative dirs)."""
    return parent == "" or child == parent or child.startswith(parent + "/")


def depth(rel_dir: str) -> int:
    return 0 if rel_dir == "" else rel_dir.count("/") + 1


@dataclass
class _Tree:
    children: dict[Dir, set[Dir]] = field(default_factory=lambda: defaultdict(set))
    files: dict[Dir, list[tuple[str, int]]] = field(default_factory=lambda: defaultdict(list))  # (hash, size) of direct files
    blocked: set[Dir] = field(default_factory=set)  # subtree has a file of unknown content
    locations: dict[str, list[Dir]] = field(default_factory=lambda: defaultdict(list))
    keepers: dict[str, Dir] = field(default_factory=dict)  # where the chosen copy of each hash lives

    def subtree_files(self, directory: Dir) -> list[tuple[str, int]]:
        keys: list[tuple[str, int]] = []
        stack = [directory]
        while stack:
            current = stack.pop()
            keys.extend(self.files.get(current, ()))
            stack.extend(self.children.get(current, ()))
        return keys


def _build_tree(conn: sqlite3.Connection) -> tuple[_Tree, set[int]]:
    tree = _Tree()
    volume_ids: set[int] = set()
    rows = conn.execute("SELECT volume_id, rel_path, size, full_hash FROM files WHERE missing = 0")
    for row in rows:
        volume_ids.add(row["volume_id"])
        directory: Dir = (row["volume_id"], row["rel_path"].rpartition("/")[0])
        chain = ancestors(directory)
        for child, parent in zip(chain, chain[1:]):
            tree.children[parent].add(child)
        if row["size"] == 0:
            continue
        if row["full_hash"] is None:
            tree.blocked.update(chain)
            continue
        tree.files[directory].append((row["full_hash"], row["size"]))
        tree.locations[row["full_hash"]].append(directory)
    for row in conn.execute(
        "SELECT r.full_hash, f.volume_id, f.rel_path FROM duplicate_resolutions r JOIN files f ON f.id = r.keeper_file_id"
    ):
        tree.keepers[row["full_hash"]] = (row["volume_id"], row["rel_path"].rpartition("/")[0])
    return tree, volume_ids


def _covering_folder(tree: _Tree, directory: Dir, keys: set[str]) -> Dir | None:
    """Deepest folder outside `directory` that holds a copy of every key."""
    volume_id, rel_dir = directory
    own_ancestors = set(ancestors(directory))

    def outside(location: Dir) -> bool:
        return location[0] != volume_id or not is_inside(location[1], rel_dir)

    candidates: set[Dir] | None = None
    for key in sorted(keys, key=lambda k: len(tree.locations[k])):
        reachable: set[Dir] = set()
        for location in tree.locations[key]:
            if outside(location):
                reachable.update(ancestors(location))
        reachable -= own_ancestors
        candidates = reachable if candidates is None else candidates & reachable
        if not candidates:
            return None
    if not candidates:
        return None
    def kept_inside(candidate: Dir) -> int:
        return sum(
            1
            for key in keys
            if (kept := tree.keepers.get(key)) and kept[0] == candidate[0] and is_inside(kept[1], candidate[1])
        )

    # Prefer the folder that already holds the chosen copies, then the tightest one.
    best = max(candidates, key=lambda d: (kept_inside(d), depth(d[1]), d[0] == volume_id, -d[0], d[1]))

    # Climb while the parent holds nothing more than `best`, so "Backup" is
    # reported instead of "Backup/Fotos/2019" when Backup holds only that.
    count = len(tree.subtree_files(best))
    while True:
        parent_rel = parent_dir(best[1])
        if parent_rel is None:
            break
        parent = (best[0], parent_rel)
        if parent in own_ancestors or parent in tree.blocked or len(tree.subtree_files(parent)) != count:
            break
        best = parent
    return best


def find_folder_duplicates(conn: sqlite3.Connection, min_files: int | None = None) -> int:
    """Recompute the folder_duplicates table. Returns the number of folders reported."""
    min_files = config.FOLDER_MIN_FILES if min_files is None else min_files
    tree, volume_ids = _build_tree(conn)
    found: list[tuple] = []
    reported_identical: set[tuple[Dir, Dir]] = set()
    stack: list[Dir] = sorted(((volume_id, "") for volume_id in volume_ids), reverse=True)
    while stack:
        directory = stack.pop()
        children = sorted(tree.children.get(directory, ()), reverse=True)
        if directory in tree.blocked:
            stack.extend(children)
            continue
        content = tree.subtree_files(directory)
        if len(content) < min_files:
            continue  # subfolders hold even fewer files
        keys = [key for key, _ in content]
        other = _covering_folder(tree, directory, set(keys))
        if other is None:
            stack.extend(children)
            continue
        identical = other not in tree.blocked and Counter(key for key, _ in tree.subtree_files(other)) == Counter(keys)
        if identical:
            if (other, directory) in reported_identical:
                continue
            reported_identical.add((directory, other))
        found.append((directory[0], directory[1], len(keys), sum(size for _, size in content), other[0], other[1], int(identical)))

    conn.execute("DELETE FROM folder_duplicates")
    conn.executemany(
        "INSERT INTO folder_duplicates(volume_id, rel_dir, file_count, bytes, other_volume_id, other_rel_dir, identical)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        found,
    )
    conn.commit()
    return len(found)


def list_folder_duplicates(conn: sqlite3.Connection, limit: int = 50, offset: int = 0) -> list[dict]:
    rows = conn.execute(
        """
        SELECT d.*, v.name AS volume_name, o.name AS other_volume_name
        FROM folder_duplicates d
        JOIN volumes v ON v.id = d.volume_id
        JOIN volumes o ON o.id = d.other_volume_id
        ORDER BY d.bytes DESC, v.name, d.rel_dir
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    result = []
    for row in rows:
        decision = conn.execute(
            "SELECT keep_volume_id, keep_rel_dir FROM folder_decisions"
            " WHERE (keep_volume_id = ? AND keep_rel_dir = ? AND drop_volume_id = ? AND drop_rel_dir = ?)"
            "    OR (keep_volume_id = ? AND keep_rel_dir = ? AND drop_volume_id = ? AND drop_rel_dir = ?)"
            " ORDER BY id DESC LIMIT 1",
            (row["other_volume_id"], row["other_rel_dir"], row["volume_id"], row["rel_dir"],
             row["volume_id"], row["rel_dir"], row["other_volume_id"], row["other_rel_dir"]),
        ).fetchone()
        kept = None
        if decision is not None:
            kept = "this" if (decision["keep_volume_id"], decision["keep_rel_dir"]) == (row["volume_id"], row["rel_dir"]) else "other"
        result.append({**dict(row), "kept": kept})
    return result


def summary(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS folders, COALESCE(SUM(bytes), 0) AS bytes, COALESCE(SUM(identical), 0) AS identical"
        " FROM folder_duplicates"
    ).fetchone()
    return dict(row)


def _files_in(conn: sqlite3.Connection, directory: Dir) -> list[sqlite3.Row]:
    volume_id, rel_dir = directory
    if rel_dir == "":
        return conn.execute(
            "SELECT * FROM files WHERE volume_id = ? AND missing = 0 AND full_hash IS NOT NULL", (volume_id,)
        ).fetchall()
    prefix = rel_dir + "/"
    return conn.execute(
        "SELECT * FROM files WHERE volume_id = ? AND missing = 0 AND full_hash IS NOT NULL"
        " AND substr(rel_path, 1, ?) = ?",
        (volume_id, len(prefix), prefix),
    ).fetchall()


def prefer_folder(conn: sqlite3.Connection, keep: Dir, drop: Dir) -> int:
    """Make the copies inside `keep` the keepers instead of the copies inside `drop`.

    Only groups whose current keeper is inside `drop` change. Nothing is moved
    or deleted. Returns how many keeper choices changed.
    """
    if keep == drop:
        raise ValueError("Choose two different folders.")
    keep_files = _files_in(conn, keep)
    drop_ids = {row["id"] for row in _files_in(conn, drop)}
    by_hash: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in keep_files:
        if row["id"] not in drop_ids:  # `keep` may contain `drop` (e.g. a volume root)
            by_hash[row["full_hash"]].append(row)

    changed = 0
    now = utc_now()
    for row in _files_in(conn, drop):
        candidates = by_hash.get(row["full_hash"])
        if not candidates:
            continue
        current = conn.execute(
            "SELECT keeper_file_id FROM duplicate_resolutions WHERE full_hash = ?", (row["full_hash"],)
        ).fetchone()
        if current is not None and current["keeper_file_id"] not in drop_ids:
            continue  # the kept copy is already outside the folder being dropped
        new_keeper = min(candidates, key=keeper_sort_key)
        conn.execute(
            "INSERT INTO duplicate_resolutions(full_hash, keeper_file_id, decided_by, decided_at)"
            " VALUES (?, ?, 'user', ?)"
            " ON CONFLICT(full_hash) DO UPDATE SET keeper_file_id = excluded.keeper_file_id,"
            " decided_by = 'user', decided_at = excluded.decided_at",
            (row["full_hash"], new_keeper["id"], now),
        )
        changed += 1
    conn.execute(
        "INSERT INTO folder_decisions(keep_volume_id, keep_rel_dir, drop_volume_id, drop_rel_dir, files_changed, decided_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (keep[0], keep[1], drop[0], drop[1], changed, now),
    )
    conn.commit()
    return changed
