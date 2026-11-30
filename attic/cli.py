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
    except (KeyError, ValueError, FileNotFoundError) as error:
        print(f"Error: {error}")
        return 1
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
