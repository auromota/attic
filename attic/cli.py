"""Command line entry point.

Typical session with a drive plugged in as E:

    attic register "HD Seagate azul" E:\\
    attic scan "HD Seagate azul"
    attic metadata
    attic hash
    attic dupes      # exact duplicates and duplicate folders
    attic visual     # thumbnails + perceptual hashes
    attic similar    # near-duplicate photos
    attic pairs      # RAW + JPEG of the same shot
    attic plan       # where every kept file goes (nothing is copied)
    attic video probe / attic encode run   # phase 4: selective AV1
    attic sync next / attic sync copy       # phase 5: copy into the Sync folder
    attic serve
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config, db, duplicates, folders, hashing, metadata, pairs, reports, scanner, similar, volumes
from .reports import human_bytes


def _print_line(text: str) -> None:
    sys.stdout.write("\r" + text[:150].ljust(150))
    sys.stdout.flush()


def cmd_register(conn, args) -> int:
    volume = volumes.register(conn, args.name, Path(args.root))
    serial = volume["serial"] or "n/a"
    print(f"Registered '{volume['name']}' at {volume['root_path']} (serial {serial}).")
    return 0


def cmd_volumes(conn, args) -> int:
    rows = reports.volume_totals(conn)
    if not rows:
        print("No volumes registered yet. Use: attic register <name> <root>")
        return 0
    for row in rows:
        connected = "connected" if volumes.locate(row) else "offline"
        print(
            f"- {row['name']:<30} {row['files']:>9} files  {human_bytes(row['bytes']):>10}  "
            f"{connected:<9}  serial {row['serial'] or '-':<8}  last scan: {row['last_scanned_at'] or 'never'} ({row['last_status'] or '-'})"
        )
    return 0


def cmd_scan(conn, args) -> int:
    volume = volumes.get_by_name(conn, args.name)
    root = volumes.locate(volume)
    if root is None:
        print(f"'{args.name}' is not connected (last seen at {volume['root_path']}).")
        return 1
    print(f"Scanning {root} (read-only). Ctrl+C stops safely; run again to resume.")

    def progress(stats: scanner.ScanStats) -> None:
        _print_line(
            f"{stats.files_seen:,} files  {human_bytes(stats.bytes_seen)}  {stats.errors} errors  "
            f"{stats.elapsed:,.0f}s  {stats.current_dir}"
        )

    try:
        stats = scanner.scan_volume(conn, volume, root, progress=progress)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress was saved.")
        return 130
    print(f"\nDone: {stats.files_seen:,} files, {human_bytes(stats.bytes_seen)}, {stats.errors} errors.")
    if stats.skipped_links:
        print(f"Skipped {stats.skipped_links:,} junctions/links (folders that point elsewhere).")
    return 0


def cmd_metadata(conn, args) -> int:
    def progress(stats: metadata.MetadataStats) -> None:
        _print_line(f"Metadata: {stats.done:,}/{stats.total:,}  {stats.errors} errors")

    stats = metadata.extract_pending(conn, progress=progress, exiftool=args.exiftool)
    if stats.exiftool_missing:
        print("ExifTool not found. Install it from https://exiftool.org and add it to PATH (or use --exiftool).")
        return 1
    print(f"\nMetadata read for {stats.done - stats.errors:,} files; {stats.errors} errors; "
          f"{stats.skipped_disconnected:,} waiting for offline drives.")
    return 0


def cmd_hash(conn, args) -> int:
    def progress(stats: hashing.HashStats) -> None:
        _print_line(
            f"Hash ({stats.stage}): {stats.done:,}/{stats.total:,}  read {human_bytes(stats.bytes_read)}  "
            f"{stats.errors} errors"
        )

    try:
        stats = hashing.hash_candidates(conn, progress=progress)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress was saved.")
        return 130
    print(f"\nHashing done. {stats.errors} errors; {stats.skipped_disconnected:,} files waiting for offline drives.")
    return 0


def cmd_dupes(conn, args) -> int:
    decided = duplicates.auto_resolve(conn)
    summary = duplicates.summary(conn)
    print(
        f"{summary.groups:,} duplicate groups, {summary.redundant_files:,} redundant copies, "
        f"{human_bytes(summary.redundant_bytes)} reclaimable. ({decided} new automatic keeper choices)"
    )
    for group in duplicates.list_groups(conn, limit=args.top):
        print(f"\n{human_bytes(group['wasted'])} wasted - {group['copies']} copies of {human_bytes(group['size'])}")
        for row in group["files"]:
            mark = "KEEP" if row["id"] == group["keeper_file_id"] else "    "
            print(f"  {mark} [{row['volume_name']}] {row['rel_path']}")

    found = folders.find_folder_duplicates(conn)
    info = folders.summary(conn)
    print(f"\n{found:,} folders whose whole content is also somewhere else ({info['identical']:,} identical copies), "
          f"{human_bytes(info['bytes'])}.")
    for row in folders.list_folder_duplicates(conn, limit=args.top):
        relation = "identical to" if row["identical"] else "contained in"
        print(f"  [{row['volume_name']}] {row['rel_dir'] or '(whole drive)'}  ({row['file_count']:,} files, "
              f"{human_bytes(row['bytes'])})  {relation}  [{row['other_volume_name']}] {row['other_rel_dir'] or '(whole drive)'}")
    return 0


def cmd_visual(conn, args) -> int:
    from . import visual

    if args.retry_errors:
        print(f"{visual.retry_errors(conn):,} files with errors queued again.")

    def progress(stats: visual.VisualStats) -> None:
        _print_line(f"Thumbnails: {stats.done:,}/{stats.total:,}  {stats.errors} errors")

    try:
        stats = visual.process_pending(conn, config.thumbs_dir(args.db), progress=progress)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress was saved.")
        return 130
    print(f"\nThumbnails done for {stats.done - stats.errors:,} files; {stats.errors} errors; "
          f"{stats.flat:,} too uniform to compare; {stats.skipped_disconnected:,} waiting for offline drives.")
    if stats.skipped_unsupported:
        reasons = []
        if not visual.HEIF_SUPPORTED:
            reasons.append('HEIC needs pillow-heif: pip install -e ".[heic]"')
        if stats.ffmpeg_missing:
            reasons.append("videos need ffmpeg on PATH")
        print(f"{stats.skipped_unsupported:,} files waiting: " + "; ".join(reasons))
    return 0


def cmd_similar(conn, args) -> int:
    found = similar.find_similar(conn, max_distance=args.distance)
    info = similar.summary(conn)
    print(f"{found:,} groups of similar photos ({info.photos:,} photos, {info.undecided:,} groups to review). "
          "Review them in the web dashboard: attic serve")
    return 0


def cmd_pairs(conn, args) -> int:
    pairs.find_pairs(conn)
    info = pairs.summary(conn)
    print(f"{info['pairs']:,} RAW + JPEG pairs; {info['raws_without_jpeg']:,} RAW files without a JPEG.")
    return 0


def cmd_plan(conn, args) -> int:
    from . import dates, events, plan

    result = plan.build(conn)
    print(f"Plan for {result['files']:,} files.\n")
    print(f"  {'area':<22} {'files':>9} {'size':>10}  {'confirmed':>9} {'to review':>9} {'waiting':>8}")
    for row in plan.area_summary(conn):
        print(f"  {row['area']:<22} {row['files']:>9,} {human_bytes(row['bytes']):>10}  "
              f"{row['confirmed']:>9,} {row['proposed']:>9,} {row['waiting']:>8,}")
    pending_dates = dates.summary(conn)["suggested"]
    pending_events = events.summary(conn)["suggested"]
    print(f"\n{pending_events:,} events to name or reject, {pending_dates:,} inferred dates to confirm. "
          "Review everything in the web dashboard: attic serve")
    return 0


def cmd_rule(conn, args) -> int:
    from . import plan

    if args.action == "add":
        volume_id = volumes.get_by_name(conn, args.drive)["id"] if args.drive else None
        rule_id = plan.add_rule(conn, args.source, args.target, volume_id, keep_subfolders=not args.flat)
        print(f"Rule #{rule_id} added. Run 'attic plan' to apply it.")
    elif args.action == "remove":
        plan.remove_rule(conn, args.id)
        print(f"Rule #{args.id} removed. Run 'attic plan' to apply.")
    rules = plan.list_rules(conn)
    if not rules:
        print("No rules yet. Example: attic rule add \"Clientes/ACME\" \"Trabalho/ACME\"")
    for rule in rules:
        scope = rule["volume_name"] or "any drive"
        flat = "" if rule["keep_subfolders"] else "  (flat)"
        print(f"  #{rule['id']:<4} [{scope}] {rule['source_prefix']}  ->  {rule['target']}{flat}")
    return 0


def cmd_config(conn, args) -> int:
    from . import settings

    if args.key and args.value is not None:
        settings.set_value(conn, args.key, args.value)
    for key, help_text in settings.KEYS.items():
        value = settings.get(conn, key)
        if key == "work_dir" and not value:
            value = f"{settings.work_dir(conn, args.db)} (default)"
        print(f"  {key:<14} {value or '(not set)'}\n  {'':<14} {help_text}")
    return 0


def cmd_video(conn, args) -> int:
    from . import video

    if args.action == "probe":
        def progress(stats):
            _print_line(f"Probe: {stats.done:,}/{stats.total:,}  {stats.errors} errors")
        stats = video.probe_pending(conn, progress=progress)
        if stats.ffprobe_missing:
            print("ffprobe not found. Install ffmpeg (winget install Gyan.FFmpeg).")
            return 1
        print(f"\nProbed {stats.done - stats.errors:,} videos; {stats.errors} errors; "
              f"{stats.skipped_disconnected:,} waiting for offline drives.")
        return 0
    if args.action == "mark":
        video.set_mark(conn, args.path, None if args.mark == "clear" else args.mark)
        print(f"'{args.path or '(everything)'}' -> {args.mark}")
        return 0
    items = video.candidates(conn)
    total = sum(item["savings"] for item in items)
    print(f"{len(items):,} videos could be compressed, saving about {human_bytes(total)} (estimate; run the preset test).")
    print("\nBy planned folder (mark with: attic video mark \"<folder>\" compress|keep|later|clear):")
    for group in video.folder_summary(conn)[: args.top]:
        marks = ", ".join(f"{n} {m}" for m, n in group["marks"].items() if n)
        print(f"  {human_bytes(group['savings']):>10} of {human_bytes(group['bytes']):>10}  {group['folder']}  ({marks})")
    return 0


def cmd_encode(conn, args) -> int:
    from . import encode, settings

    work = settings.work_dir(conn, args.db)
    if args.action == "presets":
        current = encode.current_preset(conn)
        ffmpeg = encode.find_ffmpeg()
        available = encode.available_encoders(ffmpeg) if ffmpeg else set()
        for name, (encoder, options) in encode.PRESETS.items():
            flag = "*" if name == current else " "
            note = "" if encoder in available else "  (encoder not available here)"
            print(f" {flag} {name:<12} {encoder:<10} {' '.join(options)}{note}")
        print("\nChoose one with: attic config encode_preset <name>")
        return 0
    if args.action == "test":
        presets = args.presets.split(",") if args.presets else None
        count = encode.queue_test(conn, args.file_ids, presets)
        print(f"{count} test encodes queued. Run 'attic encode run', then compare them in the dashboard (Videos).")
        return 0
    if args.action == "queue":
        count = encode.queue_marked(conn, args.preset, retry_failed=args.retry_failed)
        print(f"{count} videos queued with preset {args.preset or encode.current_preset(conn)}.")
        return 0
    if args.action == "run":
        def progress(stats):
            _print_line(f"Encoded {stats.done}, failed {stats.failed}  now: {stats.current}")
        try:
            stats = encode.run_queue(conn, work, limit=args.limit, progress=progress)
        except KeyboardInterrupt:
            print("\nStopped. The current video went back to the queue.")
            return 130
        if stats.ffmpeg_missing:
            print("ffmpeg not found. Install it (winget install Gyan.FFmpeg).")
            return 1
        print(f"\n{stats.done} encoded, {stats.failed} failed, {stats.skipped_disconnected} waiting for offline drives. "
              "Review them in the dashboard (Videos).")
        return 0
    if args.action in ("approve", "reject"):
        encode.decide(conn, args.job_id, approve=args.action == "approve")
        print(f"Job #{args.job_id} {args.action}d.")
        return 0
    info = encode.summary(conn)
    print(", ".join(f"{k}: {v}" for k, v in info.items() if k != "approved_saved")
          + f"; approved saves {human_bytes(info['approved_saved'])}")
    for job in encode.list_jobs(conn, limit=args.top):
        kind = "test " if job["is_test"] else ""
        ratio = f"{job['ratio']:.0%} of original" if job["ratio"] else (job["error"] or "")
        print(f"  #{job['id']:<5} {kind}{job['status']:<9} {job['preset']:<11} {job['name']}  {ratio}")
    return 0


def cmd_sync(conn, args) -> int:
    from . import consolidate, settings

    if args.action == "next":
        batch_id = consolidate.plan_batch(conn, int(args.max_gb * 1024**3), force=args.force)
        if batch_id is None:
            print("Everything confirmed is already in the Sync folder.")
            return 0
        batch = consolidate.list_batches(conn)[0]
        print(f"Batch #{batch_id}: {batch['files']:,} files, {human_bytes(batch['bytes'])}: " + ", ".join(batch["units"]))
        print(f"Copy it with: attic sync copy {batch_id}")
        return 0
    if args.action == "copy":
        sync_dir = settings.sync_dir(conn)
        batch = args.batch or (consolidate.open_batch(conn) or {"id": None})["id"]
        if batch is None:
            print("No batch to copy. Create one with: attic sync next")
            return 1

        def progress(stats):
            _print_line(f"Copied {stats.copied:,} ({human_bytes(stats.bytes)}), {stats.failed} failed")
        stats = consolidate.copy_batch(conn, batch, sync_dir, progress=progress)
        print(f"\nBatch #{batch}: {stats.copied:,} copied and verified, {stats.already_there} already there, "
              f"{stats.failed} failed, {stats.skipped_disconnected} waiting for drives: {', '.join(sorted(stats.offline_volumes)) or '-'}.")
        if consolidate.list_batches(conn) and next(b for b in consolidate.list_batches(conn) if b["id"] == batch)["status"] == "copied":
            print(f"When the Sync app finishes uploading, run: attic sync uploaded {batch}")
        return 0 if stats.failed == 0 else 1
    if args.action == "uploaded":
        consolidate.mark_uploaded(conn, args.batch)
        print(f"Batch #{args.batch} marked as uploaded.")
        return 0
    if args.action == "undo":
        moved = consolidate.undo_batch(conn, args.batch, settings.sync_dir(conn), settings.work_dir(conn, args.db))
        print(f"{moved} copies moved out of the Sync folder into the work folder (nothing deleted).")
        return 0
    if args.action == "relocate":
        result = consolidate.relocate(conn, settings.sync_dir(conn), settings.work_dir(conn, args.db))
        print(f"{result['moved']} copies moved inside the Sync folder, {result['removed']} moved out of it.")
        return 0
    if args.action == "drives":
        for row in consolidate.drive_report(conn):
            status = "can be retired" if row["can_retire"] else "still needed"
            print(f"  {row['name']:<30} {row['uploaded']:,}/{row['planned']:,} uploaded, "
                  f"{row['unconfirmed']:,} not confirmed  -> {status}")
        return 0
    pending = consolidate.pending_summary(conn)
    print(f"Waiting to be copied: {pending['files']:,} files, {human_bytes(pending['bytes'])}.")
    for batch in consolidate.list_batches(conn)[: args.top]:
        print(f"  #{batch['id']:<4} {batch['status']:<9} {batch['files']:>7,} files {human_bytes(batch['bytes']):>10}  "
              + ", ".join(batch["units"]))
    return 0


def cmd_discards(conn, args) -> int:
    from . import consolidate, settings

    path = Path(args.csv) if args.csv else settings.work_dir(conn, args.db) / "discards.csv"
    count = consolidate.write_discard_list(conn, path)
    print(f"{count:,} files stay behind on the old drives. List written to {path}")
    return 0


def cmd_report(conn, args) -> int:
    data = reports.overview(conn)
    print(f"Catalog: {data['files']:,} files, {human_bytes(data['bytes'])}")
    print(f"Duplicates: {human_bytes(data['redundant_bytes'])} in {data['redundant_files']:,} redundant copies")
    print(f"Unique content: {human_bytes(data['unique_bytes'])}")
    print(f"Pending: {data['hash_pending']:,} files to hash, {data['metadata_pending']:,} to read metadata, "
          f"{data['visual_pending']:,} to thumbnail")
    print("\nBy kind:")
    for row in reports.kind_totals(conn):
        print(f"  {row['media_kind']:<11} {row['files']:>9,} files  {human_bytes(row['bytes']):>10}")
    return 0


def cmd_serve(conn, args) -> int:
    import uvicorn

    from .web.app import create_app

    conn.close()
    print(f"Open http://{'localhost' if args.host == '127.0.0.1' else args.host}:{args.port} in your browser.")
    uvicorn.run(create_app(args.db), host=args.host, port=args.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="attic", description="Catalog and deduplicate files across drives.")
    parser.add_argument("--db", type=Path, default=config.DEFAULT_DB_PATH, help="catalog database file")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("register", help="register a drive (or folder) under a friendly name")
    p.add_argument("name")
    p.add_argument("root")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("volumes", help="list registered drives")
    p.set_defaults(func=cmd_volumes)

    p = sub.add_parser("scan", help="inventory a registered drive (read-only)")
    p.add_argument("name")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("metadata", help="read photo/video metadata with ExifTool")
    p.add_argument("--exiftool", help="path to exiftool executable")
    p.set_defaults(func=cmd_metadata)

    p = sub.add_parser("hash", help="hash files that may have duplicates")
    p.set_defaults(func=cmd_hash)

    p = sub.add_parser("dupes", help="choose keepers, list the biggest duplicate groups and duplicate folders")
    p.add_argument("--top", type=int, default=10)
    p.set_defaults(func=cmd_dupes)

    p = sub.add_parser("visual", help="make thumbnails and perceptual hashes (images and videos)")
    p.add_argument("--retry-errors", action="store_true", help="try again files that failed before")
    p.set_defaults(func=cmd_visual)

    p = sub.add_parser("similar", help="group near-duplicate photos (run after visual)")
    p.add_argument("--distance", type=int, default=None,
                   help=f"max differing bits out of 64 (default {config.SIMILAR_MAX_DISTANCE}; higher finds more, with more false matches)")
    p.set_defaults(func=cmd_similar)

    p = sub.add_parser("pairs", help="pair RAW and JPEG files of the same shot (run after metadata)")
    p.set_defaults(func=cmd_pairs)

    p = sub.add_parser("plan", help="propose a destination for every kept file (nothing is copied)")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("rule", help="rules of your own: everything under a folder goes to a target")
    rule_sub = p.add_subparsers(dest="action", required=True)
    r = rule_sub.add_parser("add", help="add a rule")
    r.add_argument("source", help="folder relative to the drive root, e.g. Clientes/ACME")
    r.add_argument("target", help="destination, e.g. Trabalho/ACME")
    r.add_argument("--drive", help="only for this registered drive (default: any drive)")
    r.add_argument("--flat", action="store_true", help="do not keep the subfolders below the source")
    rule_sub.add_parser("list", help="list rules")
    r = rule_sub.add_parser("remove", help="remove a rule")
    r.add_argument("id", type=int)
    p.set_defaults(func=cmd_rule)

    p = sub.add_parser("config", help="show or change settings (sync_dir, work_dir, encode_preset)")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("video", help="phase 4: video details and compression marks")
    video_sub = p.add_subparsers(dest="action", required=True)
    video_sub.add_parser("probe", help="read codec, bitrate and HDR with ffprobe")
    v = video_sub.add_parser("list", help="compression candidates by planned folder")
    v.add_argument("--top", type=int, default=30)
    v = video_sub.add_parser("mark", help="mark a planned folder or file")
    v.add_argument("path", help="planned folder, e.g. 'Galeria Pessoal/2019' ('' = everything)")
    v.add_argument("mark", choices=["compress", "keep", "later", "clear"])
    p.set_defaults(func=cmd_video)

    p = sub.add_parser("encode", help="phase 4: AV1 encoding queue")
    enc_sub = p.add_subparsers(dest="action", required=True)
    enc_sub.add_parser("presets", help="list presets")
    e = enc_sub.add_parser("test", help="encode some videos with several presets to compare")
    e.add_argument("file_ids", type=int, nargs="+")
    e.add_argument("--presets", help="comma separated (default: the three NVENC presets)")
    e = enc_sub.add_parser("queue", help="queue every video marked 'compress'")
    e.add_argument("--preset")
    e.add_argument("--retry-failed", action="store_true")
    e = enc_sub.add_parser("run", help="encode the queue (Ctrl+C stops safely)")
    e.add_argument("--limit", type=int)
    e = enc_sub.add_parser("list", help="jobs and results")
    e.add_argument("--top", type=int, default=30)
    for action in ("approve", "reject"):
        e = enc_sub.add_parser(action, help=f"{action} a finished encode")
        e.add_argument("job_id", type=int)
    p.set_defaults(func=cmd_encode)

    p = sub.add_parser("sync", help="phase 5: copy confirmed files into the Sync folder")
    sync_sub = p.add_subparsers(dest="action", required=True)
    s_ = sync_sub.add_parser("status", help="batches and what is left")
    s_.add_argument("--top", type=int, default=20)
    s_ = sync_sub.add_parser("next", help="plan the next batch")
    s_.add_argument("--max-gb", type=float, default=200)
    s_.add_argument("--force", action="store_true", help="even if the previous batch is not uploaded yet")
    s_ = sync_sub.add_parser("copy", help="copy and verify a batch")
    s_.add_argument("batch", type=int, nargs="?")
    for action, text in (("uploaded", "mark a batch as uploaded by the Sync app"),
                         ("undo", "move a batch's copies out of the Sync folder")):
        s_ = sync_sub.add_parser(action, help=text)
        s_.add_argument("batch", type=int)
    sync_sub.add_parser("relocate", help="follow plan changes for files already copied")
    sync_sub.add_parser("drives", help="which old drives can be retired")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("discards", help="write the list of files that stay behind (CSV)")
    p.add_argument("--csv")
    p.set_defaults(func=cmd_discards)

    p = sub.add_parser("report", help="catalog summary")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("serve", help="open the local web dashboard")
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach it from other devices on your network")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = db.connect(args.db)
    try:
        return args.func(conn, args)
    except (KeyError, ValueError, OSError) as error:
        print(f"Error: {error}")
        return 1
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
