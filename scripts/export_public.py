#!/usr/bin/env python3
"""Copy data/series.db to public/series.db, dropping every column whose
name starts with the enclosure_ prefix.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

SRC = "data/series.db"
DST = "public/series.db"


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def export_db(src_path: Path, dst_path: Path) -> list[tuple[str, int, int]]:
    if not src_path.exists():
        raise FileNotFoundError(f"source database not found: {src_path}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_path.name}.", dir=dst_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)

    stats: list[tuple[str, int, int]] = []
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(tmp_path)
    try:
        dst.execute("ATTACH DATABASE ? AS src", (str(src_path),))
        tables = [
            r[0]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid"
            )
        ]
        for table in tables:
            cols = [r[1] for r in src.execute(f"PRAGMA table_info({table})")]
            keep = [c for c in cols if not c.startswith("enclosure_")]
            keep_sql = ", ".join(keep)
            dst.execute(f"CREATE TABLE {table} AS SELECT {keep_sql} FROM src.{table}")
            row_count = dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            stats.append((table, row_count, len(keep)))
        dst.commit()
    except Exception:
        dst.close()
        src.close()
        tmp_path.unlink(missing_ok=True)
        raise

    dst.close()
    src.close()
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, dst_path)
    return stats


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a trimmed public SQLite database without enclosure_ columns."
    )
    parser.add_argument("--src", default=SRC, help=f"Source database (default: {SRC})")
    parser.add_argument("--dst", default=DST, help=f"Destination database (default: {DST})")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    src_path = Path(args.src)
    dst_path = Path(args.dst)

    print(f"Exporting {src_path} -> {dst_path}")
    stats = export_db(src_path, dst_path)
    name_width = max((len(name) for name, _, _ in stats), default=0)
    for name, rows, cols in stats:
        print(f"  {name:<{name_width}} : {rows:>6,} rows ({cols} cols)")

    src_size = src_path.stat().st_size
    dst_size = dst_path.stat().st_size
    saved_pct = (1 - dst_size / src_size) * 100 if src_size else 0.0
    print(
        f"Exported {dst_path} ({format_bytes(dst_size)}, "
        f"{saved_pct:.0f}% smaller than {format_bytes(src_size)})"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # noqa: BLE001
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)
