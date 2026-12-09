#!/usr/bin/env bash
set -euo pipefail
umask 077
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_db="${1:-$project_dir/data/anime_bday.db}"
backup_dir="${2:-$(dirname "$source_db")/backups}"

python3 - "$source_db" "$backup_dir" "${BACKUP_KEEP:-14}" <<'PY'
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import fcntl
import os
import re
import sqlite3
import sys
import tempfile

source, directory = (Path(arg).resolve() for arg in sys.argv[1:3])
if not re.fullmatch(r"[1-9][0-9]*", sys.argv[3]):
    raise SystemExit("BACKUP_KEEP must be a positive integer")
keep = int(sys.argv[3])
if not source.is_file():
    raise SystemExit(f"Database does not exist: {source}")
directory.mkdir(parents=True, exist_ok=True)
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
with tempfile.NamedTemporaryFile(prefix=f"anime_bday_{stamp}_", suffix=".partial", dir=directory, delete=False) as f:
    staging = Path(f.name)
try:
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30.0)) as src:
        with closing(sqlite3.connect(staging, timeout=30.0)) as dst:
            src.backup(dst, pages=256, sleep=0.1)
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise SystemExit("SQLite backup verification failed")
    final = staging.with_suffix(".db")
    # Serialize publication and pruning when cron overlaps a manual backup.
    lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        staging.replace(final)
        older = [p for p in directory.iterdir() if
                 re.fullmatch(r"anime_bday_[0-9]{8}T[0-9]{6}Z_[a-z0-9_]+\.db", p.name)
                 and p not in (source, final) and not p.is_symlink() and p.is_file()]
        older.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
        for snapshot in older[keep - 1:]:
            snapshot.unlink()
    finally:
        os.close(lock)
    print(final)
finally:
    staging.unlink(missing_ok=True)
PY
