"""User rules: "everything under this folder goes to that target".

Explicit rules come before every implicit guess, including the camera EXIF
rule of the Galeria Pessoal (e.g. work photos kept under Clientes/X).
"""

from __future__ import annotations

import sqlite3
import unicodedata


def fold(text: str) -> str:
    """Case- and accent-insensitive form used for matching."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def load(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM user_rules").fetchall()


def match_rule(rules: list[sqlite3.Row], volume_id: int, rel_path: str) -> tuple[sqlite3.Row, str] | None:
    """Longest matching rule and the part of the path below its folder."""
    folded = fold(rel_path)
    best = None
    for rule in rules:
        if rule["volume_id"] is not None and rule["volume_id"] != volume_id:
            continue
        prefix = fold(rule["source_prefix"].strip("/"))
        if prefix and not folded.startswith(prefix + "/"):
            continue
        if best is None or len(prefix) > len(fold(best["source_prefix"].strip("/"))):
            best = rule
    if best is None:
        return None
    rest = rel_path[len(best["source_prefix"].strip("/")):].strip("/")
    return best, rest
