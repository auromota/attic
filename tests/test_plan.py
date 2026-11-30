from __future__ import annotations

import pytest

from attic import ai, db, events, hashing, plan, scanner, volumes

from .conftest import write


def setup(tmp_path):
    root = tmp_path / "hd"
    files = {
        "DCIM/100CANON/IMG_0001.JPG": b"camera1",
        "DCIM/100CANON/IMG_0002.JPG": b"camera22",
        "DCIM/100CANON/IMG_0003.JPG": b"camera333",          # camera, no date at all
        "Backup/IMG_0001.JPG": b"camera1",                    # exact copy, loses to DCIM? (keeper rules)
        "Celular/WhatsApp Images/IMG-20190312-WA0001.jpg": b"wa1",
        "Celular/WhatsApp Images/IMG-20190312-WA0002.jpg": b"wa22",
        "Celular/Screenshots/Screenshot_20190401-101500.png": b"shot",
        "Clientes/ACME/logo.ai": b"logo",
        "Clientes/ACME/2019/proposta.docx": b"prop",
        "Faculdade/Calculo/lista1.pdf": b"lista",
        "Trabalhos escolares/historia.docx": b"hist",
        "Downloads/setup.exe": b"exe",
        "AppData-ish/cache/blob.bin": b"blob",
        "Diversos/coisa.txt": b"coisa",
        "Musicas/song.mp3": b"song",
    }
    for path, data in files.items():
        write(root / path, data)
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "HD Azul", root)
    scanner.scan_volume(conn, volume, root)
    hashing.hash_candidates(conn)

    def exif(path, when, model="EOS 80D"):
        conn.execute("UPDATE files SET capture_date = ?, camera_model = ? WHERE rel_path = ?", (when, model, path))

    exif("DCIM/100CANON/IMG_0001.JPG", "2019-03-12T10:00:00")
    exif("Backup/IMG_0001.JPG", "2019-03-12T10:00:00")
    exif("DCIM/100CANON/IMG_0002.JPG", "2019-03-30T23:10:00")
    exif("DCIM/100CANON/IMG_0003.JPG", None)
    conn.commit()
    return conn, volume


def proposals(conn):
    return {
        row["rel_path"]: row
        for row in conn.execute(
            "SELECT f.rel_path, p.* FROM proposals p JOIN files f ON f.id = p.file_id"
        )
    }


def target(row):
    return f"{row['target_dir']}/{row['target_name']}"


def test_decision_flow(tmp_path):
    conn, volume = setup(tmp_path)
    plan.add_rule(conn, "Clientes/ACME", "Trabalho/ACME")
    result = plan.build(conn)
    p = proposals(conn)

    # Exact copy that lost to the keeper gets no destination.
    assert ("Backup/IMG_0001.JPG" in p) != ("DCIM/100CANON/IMG_0001.JPG" in p)
    camera = p.get("DCIM/100CANON/IMG_0001.JPG") or p["Backup/IMG_0001.JPG"]
    assert camera["target_dir"] == "Galeria Pessoal/2019/03 - Março/2019-03-12"
    assert (camera["reason"], camera["confidence"], camera["status"]) == ("camera", "high", "proposed")
    assert p["DCIM/100CANON/IMG_0002.JPG"]["target_dir"] == "Galeria Pessoal/2019/03 - Março/2019-03-30"
    # Camera file with no date: inferred date waits for confirmation.
    assert p["DCIM/100CANON/IMG_0003.JPG"]["status"] == "waiting"

    wa = p["Celular/WhatsApp Images/IMG-20190312-WA0001.jpg"]
    assert (wa["area"], wa["target_dir"], wa["reason"]) == ("_Triagem", "_Triagem/Recebidas/2019", "received")
    shot = p["Celular/Screenshots/Screenshot_20190401-101500.png"]
    assert shot["target_dir"] == "_Triagem/Prints/2019"

    assert target(p["Clientes/ACME/logo.ai"]) == "Trabalho/ACME/logo.ai"
    assert target(p["Clientes/ACME/2019/proposta.docx"]) == "Trabalho/ACME/2019/proposta.docx"
    assert p["Clientes/ACME/logo.ai"]["reason"] == "user_rule"

    assert target(p["Faculdade/Calculo/lista1.pdf"]) == "Estudos/Faculdade/Calculo/lista1.pdf"
    assert p["Trabalhos escolares/historia.docx"]["area"] == "Estudos"
    assert p["Downloads/setup.exe"]["target_dir"] == "_Para Apagar/Instaladores/HD Azul/Downloads"
    assert p["AppData-ish/cache/blob.bin"]["area"] == "_Para Apagar"
    assert target(p["Diversos/coisa.txt"]) == "_Triagem/HD Azul/Diversos/coisa.txt"
    assert result["files"] == len(p)


def test_ai_labels_route_received_photos(tmp_path):
    conn, volume = setup(tmp_path)
    ids = {r["rel_path"]: r["id"] for r in conn.execute("SELECT id, rel_path FROM files")}
    ai.store_labels(conn, [
        (ids["Celular/WhatsApp Images/IMG-20190312-WA0001.jpg"], "people", 0.8),
        (ids["Celular/WhatsApp Images/IMG-20190312-WA0002.jpg"], "meme", 0.9),
        (ids["Celular/Screenshots/Screenshot_20190401-101500.png"], "receipt", 0.2),  # too unsure
    ], model="test")
    # The received photo needs a confirmed day to enter the gallery.
    plan.build(conn)
    from attic import dates
    dates.decide_batch(conn, volume["id"], "Celular/WhatsApp Images", "2019-03-12", "filename", accept=True)
    plan.build(conn)
    p = proposals(conn)

    assert p["Celular/WhatsApp Images/IMG-20190312-WA0001.jpg"]["target_dir"] == (
        "Galeria Pessoal/2019/03 - Março/2019-03-12/Recebidas"
    )
    assert p["Celular/WhatsApp Images/IMG-20190312-WA0002.jpg"]["target_dir"] == "_Para Apagar/Recebidas/2019"
    assert p["Celular/Screenshots/Screenshot_20190401-101500.png"]["reason"] == "received"


def test_confirmed_event_folder_and_confirmations_survive(tmp_path):
    conn, volume = setup(tmp_path)
    plan.build(conn)
    # Confirm the batch of the camera folder for the 30th; it survives a rebuild.
    batch = next(b for b in plan.list_batches(conn, area="Galeria Pessoal") if b["source_dir"] == "DCIM/100CANON")
    assert (batch["target_dir"], batch["folders"]) == ("Galeria Pessoal/2019/03 - Março", 2)
    assert plan.confirm_batch(conn, volume["id"], "DCIM/100CANON", "Galeria Pessoal/2019/03 - Março") >= 1
    plan.build(conn)
    assert proposals(conn)["DCIM/100CANON/IMG_0002.JPG"]["status"] == "confirmed"

    # A confirmed event changes the target, so the file needs confirming again.
    now = "2026-01-01T00:00:00"
    cur = conn.execute(
        "INSERT INTO events(kind, start_at, end_at, start_day, end_day, item_count, name, status, created_at)"
        " VALUES ('busy', '2019-03-30T20:00:00', '2019-03-31T02:00:00', '2019-03-30', '2019-03-31', 1, 'Festa', 'confirmed', ?)",
        (now,),
    )
    conn.commit()
    plan.build(conn)
    row = proposals(conn)["DCIM/100CANON/IMG_0002.JPG"]
    assert row["target_dir"] == "Galeria Pessoal/2019/03 - Março/2019-03-30 a 31 - Festa"
    assert (row["reason"], row["status"]) == ("event", "proposed")


def test_name_clashes_get_numbered(tmp_path):
    root = tmp_path / "hd"
    write(root / "A/IMG_0001.JPG", b"one")
    write(root / "B/IMG_0001.JPG", b"two!")
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "HD", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET capture_date = '2019-03-12T10:00:00', camera_model = 'X'")
    conn.commit()
    plan.build(conn)
    names = sorted(row["target_name"] for row in proposals(conn).values())
    assert names == ["IMG_0001 (2).JPG", "IMG_0001.JPG"]


def test_area_summary_batches_and_confirm_area(tmp_path):
    conn, volume = setup(tmp_path)
    plan.build(conn)
    areas = {row["area"]: row for row in plan.area_summary(conn)}
    assert list(areas)[0] == "Galeria Pessoal"
    assert areas["Galeria Pessoal"]["waiting"] == 1

    batches = plan.list_batches(conn, area="Estudos")
    assert {(b["source_dir"], b["target_dir"]) for b in batches} == {
        ("Faculdade/Calculo", "Estudos/Faculdade/Calculo"),
        ("Trabalhos escolares", "Estudos/Trabalhos escolares"),
    }
    assert plan.confirm_area(conn, "Galeria Pessoal") == 2
    assert plan.confirm_area(conn, "Estudos", "medium") == 2
    assert plan.unconfirm_batch(conn, volume["id"], "Faculdade/Calculo", "Estudos/Faculdade/Calculo") == 1


def test_rules_validation(tmp_path):
    conn, volume = setup(tmp_path)
    with pytest.raises(ValueError):
        plan.add_rule(conn, "Clientes", "Clientes/X")  # not an area
    rule_id = plan.add_rule(conn, "Clientes\\ACME\\", "Trabalho/ACME: 2019", volume_id=volume["id"])
    rule = plan.list_rules(conn)[0]
    assert (rule["source_prefix"], rule["target"], rule["volume_name"]) == ("Clientes/ACME", "Trabalho/ACME 2019", "HD Azul")
    plan.remove_rule(conn, rule_id)
    with pytest.raises(ValueError):
        plan.remove_rule(conn, rule_id)


def test_similar_discards_go_to_the_discard_area(tmp_path):
    conn, volume = setup(tmp_path)
    file_id = conn.execute(
        "SELECT id FROM files WHERE rel_path = 'Celular/WhatsApp Images/IMG-20190312-WA0002.jpg'"
    ).fetchone()[0]
    conn.execute("INSERT INTO similar_decisions(file_id, decision, decided_at) VALUES (?, 'discard', 'now')", (file_id,))
    conn.commit()
    plan.build(conn)
    row = proposals(conn)["Celular/WhatsApp Images/IMG-20190312-WA0002.jpg"]
    assert (row["target_dir"], row["reason"]) == ("_Para Apagar/Fotos parecidas/HD Azul/Celular/WhatsApp Images", "similar_discard")


def test_user_rules_come_before_the_camera_rule(tmp_path):
    root = tmp_path / "hd"
    write(root / "Clientes/ACME/Evento/IMG_0001.JPG", b"work photo")
    write(root / "DCIM/IMG_0002.JPG", b"family photo")
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "HD", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET capture_date = '2019-03-12T10:00:00', camera_model = 'EOS 80D'")
    conn.commit()
    plan.add_rule(conn, "Clientes/ACME", "Trabalho/ACME")
    plan.build(conn)
    p = proposals(conn)
    assert target(p["Clientes/ACME/Evento/IMG_0001.JPG"]) == "Trabalho/ACME/Evento/IMG_0001.JPG"
    assert p["Clientes/ACME/Evento/IMG_0001.JPG"]["reason"] == "user_rule"
    assert p["DCIM/IMG_0002.JPG"]["area"] == "Galeria Pessoal"
    # Work photos do not count for gallery events either.
    assert [item.file_id for item in events.gallery_items(conn)] == [
        conn.execute("SELECT id FROM files WHERE name = 'IMG_0002.JPG'").fetchone()[0]
    ]
