"""Near-duplicate photos: the same picture resized, recompressed or re-exported.

Groups are built from perceptual hashes (see visual.py). Two photos are
similar when their hashes differ in at most `max_distance` of 64 bits.
Exact copies (same full hash) count as one picture here; they are already
handled by the exact duplicate review.

Finding every pair within the distance without comparing all photos with all
photos uses the pigeonhole principle: split the 64 bits into max_distance + 1
chunks; two hashes that differ in at most max_distance bits must agree exactly
on at least one chunk. Only photos sharing a chunk value are compared.

These groups always go through visual review. The suggestion is to keep the
largest version (most pixels); nothing is decided automatically.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from . import config
from .db import utc_now
from .duplicates import keeper_sort_key
from .visual import to_unsigned


@dataclass
class SimilarSummary:
    groups: int
    undecided: int
    photos: int


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _chunk_masks(max_distance: int) -> list[tuple[int, int]]:
    """(shift, mask) for max_distance + 1 chunks covering the 64 bits."""
    chunks = max_distance + 1
    sizes = [64 // chunks + (1 if i < 64 % chunks else 0) for i in range(chunks)]
    result, shift = [], 0
    for size in sizes:
        result.append((shift, (1 << size) - 1))
        shift += size
    return result


def similar_pairs(hashes: np.ndarray, max_distance: int) -> set[tuple[int, int]]:
    """Index pairs (i < j) whose hashes differ in at most max_distance bits."""
    pairs: set[tuple[int, int]] = set()
    for shift, mask in _chunk_masks(max_distance):
        keys = (hashes >> np.uint64(shift)) & np.uint64(mask)
        order = np.argsort(keys, kind="stable")
        sorted_keys = keys[order]
        boundaries = np.flatnonzero(np.diff(sorted_keys)) + 1
        for bucket in np.split(order, boundaries):
            if len(bucket) < 2:
                continue
            bucket = np.sort(bucket)
            values = hashes[bucket]
            for position in range(len(bucket) - 1):
                distances = np.bitwise_count(values[position + 1 :] ^ values[position])
                for offset in np.flatnonzero(distances <= max_distance):
                    pairs.add((int(bucket[position]), int(bucket[position + 1 + offset])))
    return pairs


def find_similar(conn: sqlite3.Connection, max_distance: int | None = None) -> int:
    """Recompute similar_groups. Returns the number of groups."""
    max_distance = config.SIMILAR_MAX_DISTANCE if max_distance is None else max_distance
    if not 0 <= max_distance <= 20:
        raise ValueError("max_distance must be between 0 and 20.")
    rows = conn.execute(
        "SELECT id, phash, full_hash FROM files WHERE missing = 0 AND media_kind = 'image'"
        " AND visual_status = 'done' AND phash IS NOT NULL ORDER BY id"
    ).fetchall()

    # One entry per distinct content; exact copies ride along with their content.
    content_of: dict[str, int] = {}
    members: list[list[int]] = []
    hashes: list[int] = []
    for row in rows:
        key = row["full_hash"] or f"id:{row['id']}"
        index = content_of.get(key)
        if index is None:
            content_of[key] = index = len(members)
            members.append([])
            hashes.append(to_unsigned(row["phash"]))
        members[index].append(row["id"])

    groups = _UnionFind(len(members))
    if members:
        for i, j in similar_pairs(np.array(hashes, dtype=np.uint64), max_distance):
            groups.union(i, j)

    by_root: dict[int, list[int]] = defaultdict(list)
    for index in range(len(members)):
        by_root[groups.find(index)].append(index)

    records = []
    count = 0
    for indexes in by_root.values():
        if len(indexes) < 2:
            continue
        file_ids = [file_id for index in indexes for file_id in members[index]]
        group_id = min(file_ids)
        records.extend((file_id, group_id) for file_id in file_ids)
        count += 1

    conn.execute("DELETE FROM similar_groups")
    conn.executemany("INSERT INTO similar_groups(file_id, group_id) VALUES (?, ?)", records)
    conn.commit()
    return count


def _pixels(row: sqlite3.Row) -> int:
    return (row["width"] or 0) * (row["height"] or 0)


def _group_files(conn: sqlite3.Connection, group_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT f.*, v.name AS volume_name, d.decision
        FROM similar_groups g
        JOIN files f ON f.id = g.file_id
        JOIN volumes v ON v.id = f.volume_id
        LEFT JOIN similar_decisions d ON d.file_id = f.id
        WHERE g.group_id = ?
        ORDER BY f.id
        """,
        (group_id,),
    ).fetchall()


def _versions(files: list[sqlite3.Row]) -> list[dict]:
    """Collapse exact copies: one entry per distinct picture, best copy first."""
    by_content: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in files:
        by_content[row["full_hash"] or f"id:{row['id']}"].append(row)
    versions = []
    for copies in by_content.values():
        copies.sort(key=keeper_sort_key)
        decisions = {row["decision"] for row in copies}
        versions.append(
            {
                "file": copies[0],
                "copies": len(copies),
                "file_ids": [row["id"] for row in copies],
                "pixels": _pixels(copies[0]),
                "decision": decisions.pop() if len(decisions) == 1 else None,
            }
        )
    # Suggested keeper first: most pixels, then biggest file, then the usual keeper rules.
    versions.sort(key=lambda v: (-v["pixels"], -v["file"]["size"], keeper_sort_key(v["file"])))
    return versions


def get_group(conn: sqlite3.Connection, group_id: int) -> dict | None:
    files = _group_files(conn, group_id)
    if not files:
        return None
    versions = _versions(files)
    return {
        "group_id": group_id,
        "versions": versions,
        "suggested_file_id": versions[0]["file"]["id"],
        "decided": all(v["decision"] for v in versions),
        "reclaimable": sum(v["file"]["size"] for v in versions[1:]),
    }


def list_groups(
    conn: sqlite3.Connection, limit: int = 20, offset: int = 0, undecided_only: bool = False
) -> list[dict]:
    undecided_filter = (
        "HAVING SUM(CASE WHEN d.file_id IS NULL THEN 1 ELSE 0 END) > 0" if undecided_only else ""
    )
    group_ids = conn.execute(
        f"""
        SELECT g.group_id
        FROM similar_groups g
        JOIN files f ON f.id = g.file_id
        LEFT JOIN similar_decisions d ON d.file_id = g.file_id
        GROUP BY g.group_id
        {undecided_filter}
        ORDER BY SUM(f.size) - MAX(f.size) DESC, g.group_id
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    return [group for row in group_ids if (group := get_group(conn, row["group_id"]))]


def summary(conn: sqlite3.Connection) -> SimilarSummary:
    row = conn.execute(
        """
        SELECT COUNT(*) AS groups, COALESCE(SUM(open), 0) AS undecided, COALESCE(SUM(n), 0) AS photos
        FROM (SELECT g.group_id, COUNT(*) AS n,
                     MAX(CASE WHEN d.file_id IS NULL THEN 1 ELSE 0 END) AS open
              FROM similar_groups g LEFT JOIN similar_decisions d ON d.file_id = g.file_id
              GROUP BY g.group_id)
        """
    ).fetchone()
    return SimilarSummary(row["groups"], row["undecided"], row["photos"])


def decide(conn: sqlite3.Connection, group_id: int, keep_file_ids: set[int]) -> None:
    """Record the user's choice for a whole group.

    `keep_file_ids` names the versions to keep (any copy of a version counts);
    every other version is marked discard. Passing every version means
    "these are not duplicates". Exact copies of a version share its decision.
    """
    group = get_group(conn, group_id)
    if group is None:
        raise ValueError("Unknown similar group.")
    known = {file_id for version in group["versions"] for file_id in version["file_ids"]}
    if not keep_file_ids or not keep_file_ids <= known:
        raise ValueError("Keep at least one photo from this group.")
    now = utc_now()
    for version in group["versions"]:
        decision = "keep" if keep_file_ids & set(version["file_ids"]) else "discard"
        conn.executemany(
            "INSERT INTO similar_decisions(file_id, decision, decided_at) VALUES (?, ?, ?)"
            " ON CONFLICT(file_id) DO UPDATE SET decision = excluded.decision, decided_at = excluded.decided_at",
            [(file_id, decision, now) for file_id in version["file_ids"]],
        )
    conn.commit()


def accept_suggestion(conn: sqlite3.Connection, group_id: int) -> None:
    group = get_group(conn, group_id)
    if group is None:
        raise ValueError("Unknown similar group.")
    decide(conn, group_id, {group["suggested_file_id"]})
