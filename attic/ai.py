"""Local content classification (CLIP on the GPU) - the contract the planner uses.

The model itself runs only on the Windows PC (PyTorch + CUDA), so this module
defines what the rest of the program relies on:

- LABELS: the zero-shot prompts, one per label.
- ROUTES: what the planner does with a received photo or screenshot per label.
- store_labels(): how a classifier run writes its results (table ai_labels).

`attic classify` (to be added on the PC) will load open_clip, embed each
thumbnail, pick the best label per file and call store_labels(). Nothing is
sent outside the machine.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

# label -> text prompt for zero-shot classification
LABELS: dict[str, str] = {
    "meme": "a meme with text over a picture",
    "sticker": "a cartoon sticker or emoji image",
    "text_chain": "an image full of text, a chain message or quote",
    "chat_screenshot": "a screenshot of a chat conversation on a phone",
    "screenshot": "a screenshot of a computer or phone screen",
    "receipt": "a photo of a receipt, invoice or payment slip",
    "document": "a photo or scan of a paper document",
    "id_card": "a photo of an identity card or driver's license",
    "slide": "a presentation slide or a whiteboard in a classroom",
    "people": "a photo of people",
    "landscape": "a photo of a landscape or a place",
    "pet": "a photo of a pet",
    "food": "a photo of food",
}

# What happens to a received photo or screenshot with each label:
# (area, subfolder or None, confidence). Area "gallery" means: the Galeria
# Pessoal day folder, inside a "Recebidas" subfolder.
ROUTES: dict[str, tuple[str, str | None, str]] = {
    "meme": ("_Para Apagar", "Recebidas", "medium"),
    "sticker": ("_Para Apagar", "Recebidas", "medium"),
    "text_chain": ("_Para Apagar", "Recebidas", "medium"),
    "chat_screenshot": ("_Triagem", "Prints", "low"),
    "screenshot": ("_Triagem", "Prints", "low"),
    "receipt": ("Documentos Pessoais", "Recebidos", "medium"),
    "document": ("Documentos Pessoais", "Recebidos", "medium"),
    "id_card": ("Documentos Pessoais", "Recebidos", "medium"),
    "slide": ("Estudos", "Recebidos", "medium"),
    "people": ("gallery", None, "medium"),
    "landscape": ("gallery", None, "medium"),
    "pet": ("gallery", None, "medium"),
    "food": ("gallery", None, "low"),
}

# Below this score the label is ignored and the file goes to triage.
MIN_SCORE = 0.35


def store_labels(conn: sqlite3.Connection, results: Iterable[tuple[int, str, float]], model: str) -> int:
    """Save (file_id, label, score) triples from a classifier run."""
    rows = [(file_id, label, score, model) for file_id, label, score in results if label in LABELS]
    conn.executemany(
        "INSERT INTO ai_labels(file_id, label, score, model) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(file_id) DO UPDATE SET label = excluded.label, score = excluded.score, model = excluded.model",
        rows,
    )
    conn.commit()
    return len(rows)
