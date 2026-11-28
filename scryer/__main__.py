"""`python -m scryer ...`, or `python <repo>/scryer/__main__.py ...` without installing.

The second form lets an MCP client launch the server from a checkout: run as
a script, the repo root is put on sys.path in place of this folder.
"""
import sys
from pathlib import Path

if not __package__:
    here = Path(__file__).resolve().parent
    sys.path = [p for p in sys.path if Path(p or ".").resolve() != here]
    sys.path.insert(0, str(here.parent))

from scryer.core.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
