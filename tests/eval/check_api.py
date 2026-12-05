"""Check the api questions of tests/eval/questions.toml.

    python -m tests.eval.check_api [--db API.db]
    python -m tests.eval.check_api --old-script <skill>/scripts/wowapi.py --old-db <skill>/data/api.db

Without --old-script: each answer from Scryer must contain every listed fact.
With it: the old standalone scripts (wowapi.py and secret_flags.py beside it)
answer the same questions, and the two sides must agree on every fact.
Exit 1 when any fact is missing.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from scryer.core import config
from scryer.modules.api import lookup, paths, secrets

QUESTIONS = Path(__file__).with_name("questions.toml")


def scryer_answer(q, db):
    kind, _, cmd = q["call"].partition(" ")
    if kind == "secret":
        return secrets.render(secrets.lookup(db, [q["query"]]))
    return lookup.run(cmd, q["query"], db).text


def old_answer(q, script: Path, db: Path):
    kind, _, cmd = q["call"].partition(" ")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", WOWAPI_DB=str(db))
    if kind == "secret":
        args = [str(script.with_name("secret_flags.py")), q["query"], "--db", str(db)]
    else:
        args = [str(script), cmd, q["query"]]
    p = subprocess.run([sys.executable] + args, capture_output=True, env=env)
    return p.stdout.decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--old-script", type=Path)
    ap.add_argument("--old-db", type=Path)
    a = ap.parse_args(argv)
    if a.db:
        db = a.db
    else:
        try:
            db = paths.index_path(config.load())
        except config.ConfigError:
            db = paths.API_DB
    qs = [q for q in tomllib.loads(QUESTIONS.read_text(encoding="utf-8"))["question"] if q["area"] == "api"]
    bad = 0
    print(f"index: {db}")
    for q in qs:
        new = scryer_answer(q, db)
        miss_new = [f for f in q["facts"] if f not in new]
        line = f"{q['id']:28} scryer {'ok' if not miss_new else 'MISSING ' + str(miss_new)}"
        if a.old_script:
            old = old_answer(q, a.old_script, a.old_db)
            miss_old = [f for f in q["facts"] if f not in old]
            line += f" | old {'ok' if not miss_old else 'MISSING ' + str(miss_old)}"
            bad += bool(miss_old)
        bad += bool(miss_new)
        print(line)
    print(f"{len(qs)} questions, {bad} with missing facts")
    return 1 if bad else 0


if __name__ == "__main__":
    from tests import restore_user_env
    restore_user_env()
    sys.exit(main())
