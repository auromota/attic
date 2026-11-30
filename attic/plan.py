"""Phase 3: where every kept file goes (the plan). Nothing is copied here.

Decision flow per file, the first match wins (docs/SPEC.md, Fase 3).
Explicit decisions come before implicit ones:

1. A user rule matches the source folder -> the rule's target (even for
   camera photos, e.g. work photos under Clientes/X).
2. Photo/video with camera EXIF -> Galeria Pessoal/AAAA/MM - Mês/AAAA-MM-DD
   (or the folder of a confirmed event). Without a confirmed date it waits.
3. Received (WhatsApp, Telegram...) or screenshot -> routed by the AI label
   when there is one (discard, document, gallery "Recebidas"...), else triage.
4. Installer or temporary/cache folder -> _Para Apagar (suggested).
5. A folder name says the area (Faculdade -> Estudos, Clientes -> Trabalho...).
6. Otherwise -> _Triagem/<drive>/<original folders>.

Photos marked "discard" among similar photos go to _Para Apagar. Copies that
lost to a keeper in an exact duplicate group get no destination at all.

Every proposal is confirmed by the user, usually a whole batch (same source
folder and same target) at once.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

from . import ai, config, dates, duplicates, events, metadata, rules
from .db import utc_now
from .rules import match_rule
from .selection import KEPT

GALLERY = "Galeria Pessoal"
TRIAGE = "_Triagem"
DISCARD = "_Para Apagar"
AREAS = [GALLERY, "Trabalho", "Documentos Pessoais", "Estudos", "Projetos e Hobbies", TRIAGE, DISCARD]

RECEIVED_NAME = re.compile(
    r"^(IMG|VID|AUD|PTT|STK)-\d{8}-WA\d+|whatsapp (image|video)|^telegram|^FB_IMG|^received_|^photo_\d{4}-\d{2}-\d{2}",
    re.IGNORECASE,
)
SCREENSHOT_NAME = re.compile(r"screenshot|screen shot|captura de tela|^scr_|^screen_", re.IGNORECASE)
RECEIVED_FOLDERS = {"whatsapp", "whatsapp images", "whatsapp video", "telegram", "telegram images", "received", "recebidas"}
SCREENSHOT_FOLDERS = {"screenshots", "capturas de tela", "prints", "screen shots"}

INSTALLER_EXTENSIONS = {".exe", ".msi", ".dmg", ".pkg", ".apk", ".appx", ".msix"}
JUNK_FOLDERS = {"cache", "caches", ".cache", "temp", "tmp", "temporary internet files", "crashdumps", "logs"}

# Folder name -> area. Matched on whole words, accents ignored; the deepest match wins.
AREA_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Trabalho": ("trabalho", "trabalhos", "work", "clientes", "cliente", "empresa", "job", "jobs", "freela", "freelance", "escritorio"),
    "Estudos": ("faculdade", "facul", "universidade", "curso", "cursos", "aula", "aulas", "escola", "colegio", "tcc",
                "mestrado", "doutorado", "estudos", "apostila", "apostilas", "provas", "trabalhos escolares"),
    "Documentos Pessoais": ("rg", "cpf", "cnh", "passaporte", "comprovante", "comprovantes", "contrato", "contratos",
                            "imposto de renda", "irpf", "extratos", "boletos", "notas fiscais", "certidoes", "certidao",
                            "exames", "receitas medicas", "documentos pessoais"),
    "Projetos e Hobbies": ("projetos", "projeto", "hobbies", "hobby", "games", "jogos", "artesanato", "receitas"),
}


@dataclass
class Target:
    area: str
    target_dir: str
    reason: str
    confidence: str
    status: str = "proposed"
    detail: str = ""


_fold = rules.fold


def _folders(rel_path: str) -> list[str]:
    return rel_path.split("/")[:-1]


def _join(*parts: str) -> str:
    return "/".join(part.strip("/") for part in parts if part and part.strip("/"))


# --- individual rules ------------------------------------------------------

def gallery_dir(day: date, event: dict | None) -> str:
    if event is not None:
        start, end = date.fromisoformat(event["start_day"]), date.fromisoformat(event["end_day"])
        return _join(GALLERY, events.month_folder(start), events.folder_name(start, end, event["name"]))
    return _join(GALLERY, events.month_folder(day), day.isoformat())


def is_received(row: sqlite3.Row) -> bool:
    folders = {_fold(f) for f in _folders(row["rel_path"])}
    return bool(RECEIVED_NAME.search(row["name"])) or bool(folders & RECEIVED_FOLDERS)


def is_screenshot(row: sqlite3.Row) -> bool:
    folders = {_fold(f) for f in _folders(row["rel_path"])}
    return bool(SCREENSHOT_NAME.search(row["name"])) or bool(folders & SCREENSHOT_FOLDERS)


def keyword_area(rel_path: str) -> tuple[str, int] | None:
    """(area, index of the matching folder) for the deepest folder that names an area."""
    folders = _folders(rel_path)
    for index in range(len(folders) - 1, -1, -1):
        padded = " " + re.sub(r"[^a-z0-9]+", " ", _fold(folders[index])).strip() + " "
        for keyword, area in _KEYWORDS_LONGEST_FIRST:
            if f" {keyword} " in padded:
                return area, index
    return None


# "trabalhos escolares" must win over "trabalhos": try longer keywords first.
_KEYWORDS_LONGEST_FIRST = sorted(
    ((keyword, area) for area, keywords in AREA_KEYWORDS.items() for keyword in keywords),
    key=lambda pair: -len(pair[0]),
)


def is_junk(row: sqlite3.Row) -> str | None:
    if row["extension"] in INSTALLER_EXTENSIONS:
        return "Instaladores"
    if {_fold(f) for f in _folders(row["rel_path"])} & JUNK_FOLDERS:
        return "Temporarios"
    return None


def _received_target(row: sqlite3.Row, day: date | None, event: dict | None, kind: str) -> Target:
    label, score = row["ai_label"], row["ai_score"]
    original_dir = _join(*_folders(row["rel_path"]))
    if label and score is not None and score >= ai.MIN_SCORE:
        area, sub, confidence = ai.ROUTES[label]
        if area == "gallery":
            if day is not None:
                return Target(GALLERY, _join(gallery_dir(day, event), config.RECEIVED_SUBFOLDER), "ai", confidence,
                              detail=f"{kind}, looks like {label}")
            area, sub = TRIAGE, "Recebidas sem data"
        year = str(day.year) if day else ""
        return Target(area, _join(area, sub, year), "ai", confidence, detail=f"{kind}, looks like {label}")
    folder = "Prints" if kind == "screenshot" else "Recebidas"
    return Target(TRIAGE, _join(TRIAGE, folder, str(day.year) if day else "sem data"), "received", "low",
                  detail=f"{kind}: waiting for the AI or a manual decision (from {original_dir or 'drive root'})")


def target_for(row: sqlite3.Row, user_rules: list[sqlite3.Row]) -> Target:
    when, state = dates.effective_date(row)
    precise = when is not None and len(when) >= 10
    day = date.fromisoformat(when[:10]) if precise else None
    event = (
        {"start_day": row["start_day"], "end_day": row["end_day"], "name": row["event_name"]}
        if row["event_id"] is not None and row["event_name"]
        else None
    )
    original_dir = _join(*_folders(row["rel_path"]))

    if row["similar_discard"]:
        return Target(DISCARD, _join(DISCARD, "Fotos parecidas", row["volume_name"], original_dir),
                      "similar_discard", "high", detail="smaller version of a similar photo")

    # 1. user rules: explicit, so they win over every guess below
    if matched := match_rule(user_rules, row["volume_id"], row["rel_path"]):
        rule, rest = matched
        below = str(PurePosixPath(rest).parent) if rule["keep_subfolders"] else ""
        return Target(rule["target"].split("/")[0], _join(rule["target"], "" if below == "." else below),
                      "user_rule", "high", detail=f"rule #{rule['id']}: {rule['source_prefix']}")

    # 2. camera photos and videos
    if row["from_camera"]:
        if day is None:
            return Target(TRIAGE, _join(TRIAGE, "Galeria sem data", row["volume_name"], original_dir),
                          "camera", "low", status="waiting", detail="camera file with no usable date")
        status = "waiting" if state == "waiting" else "proposed"
        detail = "date waiting for confirmation" if state == "waiting" else ""
        if event is not None:
            return Target(GALLERY, gallery_dir(day, event), "event", "high", status, detail or f"event: {row['event_name']}")
        return Target(GALLERY, gallery_dir(day, None), "camera", "high", status, detail)

    # 3. received photos and screenshots
    if row["media_kind"] in ("image", "video") and (is_received(row) or is_screenshot(row)):
        kind = "screenshot" if is_screenshot(row) and not RECEIVED_NAME.search(row["name"]) else "received"
        target = _received_target(row, day, event, kind)
        if state == "waiting" and target.area == GALLERY:
            target.status = "waiting"
        return target

    # 4. installers and temporary files
    if junk := is_junk(row):
        return Target(DISCARD, _join(DISCARD, junk, row["volume_name"], original_dir), "junk", "medium",
                      detail="installer" if junk == "Instaladores" else "temporary or cache folder")

    # 5. folder names
    if found := keyword_area(row["rel_path"]):
        area, index = found
        kept_folders = _folders(row["rel_path"])[index:]
        return Target(area, _join(area, *kept_folders), "folder_keyword", "medium",
                      detail=f"folder '{_folders(row['rel_path'])[index]}'")

    # 6. nothing matched
    return Target(TRIAGE, _join(TRIAGE, row["volume_name"], original_dir), "triage", "low")


# --- whole plan --------------------------------------------------------------

PLAN_QUERY = f"""
SELECT f.*, v.name AS volume_name,
       (f.media_kind IN ('image', 'raw', 'video') AND (f.camera_make IS NOT NULL OR f.camera_model IS NOT NULL)) AS from_camera,
       d.value AS inferred_value, d.status AS inferred_status,
       e.id AS event_id, e.start_day, e.end_day, e.name AS event_name,
       a.label AS ai_label, a.score AS ai_score,
       0 AS similar_discard
FROM files f
JOIN volumes v ON v.id = f.volume_id
LEFT JOIN date_inferences d ON d.file_id = f.id AND d.status != 'rejected'
LEFT JOIN event_files ef ON ef.file_id = f.id
LEFT JOIN events e ON e.id = ef.event_id AND e.status = 'confirmed'
LEFT JOIN ai_labels a ON a.file_id = f.id
WHERE {KEPT}
UNION ALL
SELECT f.*, v.name, 0, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 1
FROM files f
JOIN volumes v ON v.id = f.volume_id
JOIN similar_decisions s ON s.file_id = f.id AND s.decision = 'discard'
WHERE f.missing = 0
  AND (f.full_hash IS NULL OR NOT EXISTS (
       SELECT 1 FROM duplicate_resolutions r WHERE r.full_hash = f.full_hash AND r.keeper_file_id != f.id))
"""


def _resolve_name_clashes(targets: dict[int, tuple[Target, str]]) -> dict[int, str]:
    """Two different files with the same name in the same folder: 'IMG_0001 (2).jpg'."""
    names: dict[int, str] = {}
    by_place: dict[tuple[str, str], list[int]] = defaultdict(list)
    for file_id, (target, name) in targets.items():
        by_place[(_fold(target.target_dir), _fold(name))].append(file_id)
    for file_ids in by_place.values():
        file_ids.sort()
        for position, file_id in enumerate(file_ids):
            name = targets[file_id][1]
            if position:
                stem, dot, extension = name.rpartition(".")
                name = f"{stem} ({position + 1}).{extension}" if dot else f"{name} ({position + 1})"
            names[file_id] = name
    return names


def batch_dir(target: Target) -> str:
    """Gallery files are reviewed a month at a time; everything else per target folder."""
    if target.area == GALLERY:
        return "/".join(target.target_dir.split("/")[:3])
    return target.target_dir


def build(conn: sqlite3.Connection) -> dict:
    """Refresh everything the plan depends on, then recompute every proposal."""
    metadata.recompute_captures(conn)
    duplicates.auto_resolve(conn)
    inferred = dates.infer_missing(conn)
    suggested_events = events.suggest(conn)

    user_rules = rules.load(conn)
    previous = {
        row["file_id"]: row
        for row in conn.execute("SELECT file_id, target_dir, target_name, status, decided_at FROM proposals")
    }
    targets: dict[int, tuple[Target, str]] = {}
    for row in conn.execute(PLAN_QUERY).fetchall():
        targets[row["id"]] = (target_for(row, user_rules), row["name"])
    names = _resolve_name_clashes(targets)

    conn.execute("DELETE FROM proposals")
    records = []
    for file_id, (target, _) in targets.items():
        status, decided_at = target.status, None
        old = previous.get(file_id)
        if (
            old is not None and old["status"] == "confirmed" and target.status == "proposed"
            and old["target_dir"] == target.target_dir and old["target_name"] == names[file_id]
        ):
            status, decided_at = "confirmed", old["decided_at"]
        records.append((file_id, target.area, target.target_dir, names[file_id], batch_dir(target), target.reason,
                        target.detail, target.confidence, status, decided_at))
    conn.executemany(
        "INSERT INTO proposals(file_id, area, target_dir, target_name, batch_dir, reason, detail, confidence, status,"
        " decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        records,
    )
    conn.commit()
    return {"files": len(records), "dates_suggested": inferred, "events_suggested": suggested_events}


# --- review ------------------------------------------------------------------

def area_summary(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT p.area, COUNT(*) AS files, COALESCE(SUM(f.size), 0) AS bytes,
               SUM(p.status = 'confirmed') AS confirmed, SUM(p.status = 'proposed') AS proposed,
               SUM(p.status = 'waiting') AS waiting,
               SUM(p.status = 'proposed' AND p.confidence = 'high') AS sure
        FROM proposals p JOIN files f ON f.id = p.file_id
        GROUP BY p.area
        """
    ).fetchall()
    order = {area: index for index, area in enumerate(AREAS)}
    return sorted((dict(row) for row in rows), key=lambda row: (order.get(row["area"], len(AREAS)), row["area"]))


BATCH_KEY = "f.volume_id, rtrim(f.rel_path, replace(f.rel_path, '/', '')), p.batch_dir, p.status"


def list_batches(
    conn: sqlite3.Connection, area: str | None = None, status: str = "proposed", limit: int = 50, offset: int = 0
) -> list[dict]:
    """Proposals grouped by (source folder, target folder), biggest first."""
    area_filter = "AND p.area = ?" if area else ""
    params: list = [status, *( [area] if area else [] ), limit, offset]
    rows = conn.execute(
        f"""
        SELECT f.volume_id, v.name AS volume_name,
               rtrim(rtrim(f.rel_path, replace(f.rel_path, '/', '')), '/') AS source_dir,
               p.area, p.batch_dir AS target_dir, COUNT(DISTINCT p.target_dir) AS folders,
               group_concat(DISTINCT p.reason) AS reason, CASE MAX(CASE p.confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END) WHEN 0 THEN 'high' WHEN 1 THEN 'medium' ELSE 'low' END AS confidence, p.status,
               MIN(p.detail) AS detail, COUNT(*) AS files, SUM(f.size) AS bytes
        FROM proposals p JOIN files f ON f.id = p.file_id JOIN volumes v ON v.id = f.volume_id
        WHERE p.status = ? {area_filter}
        GROUP BY {BATCH_KEY}
        ORDER BY MAX(CASE p.confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END), files DESC, source_dir
        LIMIT ? OFFSET ?
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def _batch_file_ids(conn: sqlite3.Connection, volume_id: int, source_dir: str, target_dir: str, status: str) -> list[int]:
    prefix = source_dir + "/" if source_dir else ""
    return [
        row["id"]
        for row in conn.execute(
            "SELECT f.id, f.rel_path FROM proposals p JOIN files f ON f.id = p.file_id"
            " WHERE f.volume_id = ? AND p.batch_dir = ? AND p.status = ?",
            (volume_id, target_dir, status),
        )
        if row["rel_path"].startswith(prefix) and "/" not in row["rel_path"][len(prefix):]
    ]


def confirm_batch(conn: sqlite3.Connection, volume_id: int, source_dir: str, target_dir: str) -> int:
    ids = _batch_file_ids(conn, volume_id, source_dir, target_dir, "proposed")
    now = utc_now()
    conn.executemany("UPDATE proposals SET status = 'confirmed', decided_at = ? WHERE file_id = ?", [(now, i) for i in ids])
    conn.commit()
    return len(ids)


def confirm_area(conn: sqlite3.Connection, area: str, confidence: str = "high") -> int:
    """Confirm every proposed file of an area at (or above) a confidence level."""
    levels = {"high": ("high",), "medium": ("high", "medium"), "low": ("high", "medium", "low")}[confidence]
    marks = ",".join("?" * len(levels))
    cur = conn.execute(
        f"UPDATE proposals SET status = 'confirmed', decided_at = ? WHERE area = ? AND status = 'proposed' AND confidence IN ({marks})",
        (utc_now(), area, *levels),
    )
    conn.commit()
    return cur.rowcount


def unconfirm_batch(conn: sqlite3.Connection, volume_id: int, source_dir: str, target_dir: str) -> int:
    ids = _batch_file_ids(conn, volume_id, source_dir, target_dir, "confirmed")
    conn.executemany("UPDATE proposals SET status = 'proposed', decided_at = NULL WHERE file_id = ?", [(i,) for i in ids])
    conn.commit()
    return len(ids)


# --- user rules ----------------------------------------------------------------

def add_rule(conn: sqlite3.Connection, source_prefix: str, target: str, volume_id: int | None = None,
             keep_subfolders: bool = True) -> int:
    source_prefix = source_prefix.replace("\\", "/").strip("/")
    target = "/".join(events.clean_name(part) for part in target.replace("\\", "/").split("/") if part.strip())
    if not source_prefix or not target:
        raise ValueError("A rule needs a source folder and a target.")
    if target.split("/")[0] not in AREAS:
        raise ValueError(f"The target must start with one of: {', '.join(AREAS)}.")
    cur = conn.execute(
        "INSERT INTO user_rules(volume_id, source_prefix, target, keep_subfolders, created_at) VALUES (?, ?, ?, ?, ?)",
        (volume_id, source_prefix, target, int(keep_subfolders), utc_now()),
    )
    conn.commit()
    return cur.lastrowid


def list_rules(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT r.*, v.name AS volume_name FROM user_rules r LEFT JOIN volumes v ON v.id = r.volume_id ORDER BY r.id"
    ).fetchall()


def remove_rule(conn: sqlite3.Connection, rule_id: int) -> None:
    if conn.execute("DELETE FROM user_rules WHERE id = ?", (rule_id,)).rowcount == 0:
        raise ValueError(f"No rule #{rule_id}.")
    conn.commit()
