"""The extraction pipeline: WTL -> <data_root>/out/<build>/ (CSVs, wow.db).

Each file is a script run as a program (`scryer extract run <step>`, or
`python scryer/datamine/<script>.py`) and imports its siblings by bare name.
Scryer loads the ones it calls in-process through scryer.core.datamine, never
as `scryer.datamine.<name>`. Paths come from scryer.toml; see config.py.
Docs: docs/datamine/.
"""
