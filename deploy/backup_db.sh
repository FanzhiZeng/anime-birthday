#!/usr/bin/env bash
set -euo pipefail
umask 077
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_db="${1:-$project_dir/data/anime_bday.db}"
backup_dir="${2:-$(dirname "$source_db")/backups}"

python3 - "$source_db" "$backup_dir" <<'PY'
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile

source, directory = (Path(arg).resolve() for arg in sys.argv[1:])
if not source.is_file():
    raise SystemExit(f"Database does not exist: {source}")
directory.mkdir(parents=True, exist_ok=True)
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
with tempfile.NamedTemporaryFile(prefix=f"anime_bday_{stamp}_", suffix=".partial", dir=directory, delete=False) as f:
    staging = Path(f.name)
try:
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(staging)) as dst:
            src.backup(dst, pages=256, sleep=0.1)
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise SystemExit("SQLite backup verification failed")
    final = staging.with_suffix(".db")
    staging.replace(final)
    print(final)
finally:
    staging.unlink(missing_ok=True)
PY
