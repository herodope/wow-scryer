r"""Single source of truth for every literal shared across the pipeline.

Nothing else in scryer/datamine/ should contain a product code, an install
path, a CDN host or a build-filter rule.

Paths come from the user's scryer.toml (scryer.core.config): extracted data
in <data_root>/out/, cloned reference data and WTL in <data_root>/vendor/,
the client from `client`, WTL's address from `wtl_url`, the findings record
from `findings`. A script run on its own reads scryer.toml the way the CLI
does (SCRYER_CONFIG, then SCRYER_DATA_ROOT, then %LOCALAPPDATA%\scryer);
Scryer, importing these modules in-process, calls configure(cfg) with its own
loaded config. sod_allowlist.json, sod_manual.json and the shipped
builds.json are committed at the repository root; the user's own build
captures are in <data_root>/builds.json.
"""

import json as _json
import os as _os
import re
import sys as _sys
from pathlib import Path

# --- Target -----------------------------------------------------------------

# TACT product code of the live game. builds.json keys, out/ folders and WTL's
# caches use bare names for this product and '<product>:<id>' /
# '<product>-<version>' for any other.
PRODUCT_CODE = "wowf"

# The Forever beta's product code, kept for its history in builds.json and
# out/. Recycled by Blizzard across many Classic betas: see FOREVER_* below for
# the filter that separates Forever from everything else that lived on it.
BETA_PRODUCT_CODE = "wow_classic_beta"

# WoW install root -- the folder holding .build.info, NOT the flavor folder.
# The parent of scryer.toml's `client`; the stock Battle.net location when
# neither that nor auto-detection finds a client. WTL reads the same path from
# its own config.json (wowFolder), so keep the two in step.
DEFAULT_INSTALL_ROOT = r"C:\Program Files (x86)\World of Warcraft"  # betterleaks:allow (stock default)
FLAVOR_DIR = "_forever_"
INSTALL_ROOT = Path(DEFAULT_INSTALL_ROOT)   # set by configure()
GAME_DIR = INSTALL_ROOT / FLAVOR_DIR

CDN_PATH = "tpr/wow"

# --- Forever build filter ---------------------------------------------------

# THE DISCRIMINATOR IS THE VERSION REGEX. The build-ID gate is a sanity check
# with a LOUD failure mode, not a second filter.
#
# Measured 2026-09-20 against WTL's /build/list: the version lines that have
# ever lived on the recycled beta product code are 1.13, 1.60, 2.5, 3.4, 4.4
# and 5.5. Only 1.60 is Forever, and nothing else comes near it, so
# FOREVER_VERSION_PATTERN discriminates completely on its own. Measured
# 2026-11-17 against wago.tools: wowf has carried only 1.60 (14 builds, oldest
# 70245).
#
# Do not filter on date: wago.tools backfills and re-indexes older builds, so
# dates are not a reliable discriminator.
FOREVER_VERSION_PATTERN = r"^1\.6\d\."
FOREVER_VERSION_RE = re.compile(FOREVER_VERSION_PATTERN)

# Oldest Forever build ever observed (2026-09-16). This exists to catch a
# future 1.6x collision on this product code -- a build that looks like Forever
# by version but predates it. It is NOT how Forever is identified.
#
# A rejection here is never silent: a near miss (Forever's version, an older
# build ID) is reported loudly, so a real Forever build older than this number
# cannot be dropped unnoticed. If this number ever needs raising, something is
# wrong. Lower it to match reality instead.
FOREVER_MIN_BUILD_ID = 69876

# Builds seen this process that matched the version pattern but failed the ID
# gate. Callers may report these at the end of a run; warn_near_miss() also
# prints each one once, the first time it is seen.
NEAR_MISSES: list = []
_warned_near_misses: set = set()


# The SoD-era client that sod_tags.py checks Forever's trainer spells against
# (a sibling absent from it was added by Forever: sod_ported). The newest
# extracted build matching this is used. These builds are NOT Forever and are
# never diffed against it; only their SpellName IDs are read.
SOD_REFERENCE_VERSION_PATTERN = r"^1\.15\."


def classify_build(version: str, build_id: int) -> tuple:
    """(verdict, detail). Verdict is 'forever', 'near_miss' or 'foreign'.

    'near_miss' means the version says Forever but the build ID predates
    anything we have seen. That is the interesting case and the one that must
    never pass quietly -- see FOREVER_MIN_BUILD_ID above.
    """
    if not FOREVER_VERSION_RE.match(version or ""):
        return "foreign", "version does not match " + FOREVER_VERSION_PATTERN
    try:
        bid = int(build_id)
    except (TypeError, ValueError):
        return "near_miss", f"build id {build_id!r} is not an integer"
    if bid < FOREVER_MIN_BUILD_ID:
        return "near_miss", f"buildId {bid} < FOREVER_MIN_BUILD_ID {FOREVER_MIN_BUILD_ID}"
    return "forever", None


def warn_near_miss(version: str, build_id, detail: str) -> None:
    """Print a banner naming the build. Once per build per process."""
    key = (str(version), str(build_id))
    NEAR_MISSES.append({"version": version, "buildId": build_id, "detail": detail})
    if key in _warned_near_misses:
        return
    _warned_near_misses.add(key)

    bar = "!" * 78
    for line in (
        "",
        bar,
        f"  NEAR MISS: {version} build {build_id} looks like Forever but was REJECTED",
        f"  {detail}",
        "",
        "  The version pattern is what identifies Forever; the build-ID gate is only",
        "  a sanity check. A build reaching here is either a real Forever build older",
        f"  than any yet seen -- in which case LOWER FOREVER_MIN_BUILD_ID to {build_id}",
        "  in scryer/datamine/config.py and capture its buildConfig/cdnConfig before Blizzard",
        "  rotates them off the version list -- or a genuine 1.6x collision on a",
        "  recycled product code, which would be the first ever and is worth a look.",
        "",
        "  Do not ignore this: a near miss is the one rejection that must never pass quietly.",
        bar,
        "",
    ):
        print(line, file=_sys.stderr, flush=True)


def is_forever_build(version: str, build_id: int, warn: bool = True) -> bool:
    """True if this build is Forever.

    A near miss -- matches the version pattern, fails the ID gate -- is warned
    about loudly before returning False, because that combination is either a
    build we should be extracting or a collision worth knowing about. Pass
    warn=False only where the caller prints its own equivalent message.
    """
    verdict, detail = classify_build(version, build_id)
    if verdict == "near_miss" and warn:
        warn_near_miss(version, build_id, detail)
    return verdict == "forever"


# --- Endpoints --------------------------------------------------------------

DEFAULT_REGION = "us"
REGIONS = ("us", "eu", "kr", "tw", "cn")


def versions_url(region: str = DEFAULT_REGION, product: str = PRODUCT_CODE) -> str:
    """Live version list. Pipe-delimited with a '## seqn' line, not JSON."""
    return f"https://{region}.version.battle.net/v2/products/{product}/versions"


def cdns_url(region: str = DEFAULT_REGION, product: str = PRODUCT_CODE) -> str:
    """CDN host list. Same pipe-delimited format as versions_url()."""
    return f"https://{region}.version.battle.net/v2/products/{product}/cdns"


def builds_key(build_id, product: str = PRODUCT_CODE) -> str:
    """builds.json key: the bare build ID for PRODUCT_CODE, '<product>:<id>' otherwise.

    The same build ID can ship on two products (wowf and the beta share the
    1.60 line, e.g. 70245 and 70532), and each product's hashes must be captured.
    """
    return str(build_id) if product == PRODUCT_CODE else f"{product}:{build_id}"


def builds_entry_product(entry: dict) -> str:
    """The product a builds.json entry belongs to. No field means PRODUCT_CODE."""
    return entry.get("product") or PRODUCT_CODE


# --- Paths -------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]     # the Scryer checkout
SCRIPTS_DIR = Path(__file__).resolve().parent

# The build index (buildConfig/cdnConfig per build) is two files, read as one
# by load_builds(): the committed copy that ships with Scryer, and the user's
# own captures in data_root, which fetch_builds.py writes. A clone never
# changes on each sync, so `git pull` stays clean.
SHIPPED_BUILDS_JSON = REPO_ROOT / "builds.json"    # committed: the maintainer's captures
BUILDS_JSON = Path("builds.json")                  # <data_root>/builds.json, set by configure()
SOD_ALLOWLIST = REPO_ROOT / "sod_allowlist.json"   # committed: SoD tags known live in Forever
SOD_MANUAL = REPO_ROOT / "sod_manual.json"         # committed: hand-audited SoD tags

# Set by configure() from scryer.toml; see the module docstring.
DATA_ROOT = Path(".")
OUT_DIR = DATA_ROOT / "out"            # extracted data, one folder per build
REPORTS_DIR = DATA_ROOT / "reports"    # markdown the scripts' own command lines write
VENDOR_DIR = DATA_ROOT / "vendor"      # cloned third-party tools
# The local findings record parsed by check_findings.py (scryer.toml
# `findings`); None when not configured.
FINDINGS_DOC = None


def read_builds(path) -> dict:
    """One builds.json file; {} when it does not exist. Raises ValueError when
    it exists but is not a readable JSON object."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} exists but could not be read ({exc})") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def load_builds() -> dict:
    """The build index: the user's captures plus the shipped builds.json. A key
    in both keeps the shipped entry. An unreadable file counts as empty here;
    fetch_builds.py, which writes, refuses to run on one instead."""
    merged = {}
    for path in (BUILDS_JSON, SHIPPED_BUILDS_JSON):
        try:
            merged.update(read_builds(path))
        except ValueError:
            pass
    return merged


def build_out_dir(version: str) -> Path:
    """out/<version>.<build>/ for one build, e.g. out/1.60.1.69913/."""
    return OUT_DIR / version


def forever_out_dirs() -> list:
    """[(buildId, dirname)] for out/ dirs named as a Forever build version.

    A product-labelled dir such as out/wow_classic_beta-1.60.1.70532/ fails the
    version pattern and is never returned, so it cannot become a default build.
    """
    found = []
    if OUT_DIR.is_dir():
        for d in OUT_DIR.iterdir():
            parts = d.name.rsplit(".", 1)
            if (d.is_dir() and len(parts) == 2 and parts[1].isdigit()
                    and is_forever_build(d.name, int(parts[1]), warn=False)):
                found.append((int(parts[1]), d.name))
    return found


def report_path(from_version: str, to_version: str) -> Path:
    """reports/<from>_to_<to>.md"""
    return REPORTS_DIR / f"{from_version}_to_{to_version}.md"


# --- Reference data (vendor/) ---------------------------------------------

# Third-party repos cloned into VENDOR_DIR by sync_refs.py. Read-only mirrors:
# they are refreshed to match upstream exactly, never committed to. The
# listfile comes from its release download (LISTFILE_URL), not a clone.
REF_REPOS = {
    "WoWDBDefs": "https://github.com/wowdev/WoWDBDefs.git",
    "TACTKeys": "https://github.com/wowdev/TACTKeys.git",
}

# The prebuilt listfile release, the same file WTL downloads by default.
LISTFILE_URL = "https://github.com/wowdev/wow-listfile/releases/latest/download/community-listfile-withcapitals.csv"

WTL_URL = "http://localhost:5080"      # set by configure() from scryer.toml wtl_url


def _vendor_paths() -> None:
    global WOWDBDEFS_DIR, DEFINITIONS_DIR, TACTKEYS_DIR, TACTKEYS_FILE, LISTFILE_CSV, WTL_DIR
    WOWDBDEFS_DIR = VENDOR_DIR / "WoWDBDefs"
    DEFINITIONS_DIR = WOWDBDEFS_DIR / "definitions"   # WTL's definitionDir
    TACTKEYS_DIR = VENDOR_DIR / "TACTKeys"
    TACTKEYS_FILE = TACTKEYS_DIR / "WoW.txt"
    LISTFILE_CSV = VENDOR_DIR / "community-listfile-withcapitals.csv"
    WTL_DIR = VENDOR_DIR / "wow.tools.local"


_vendor_paths()


def configure(cfg) -> None:
    """Point every path at one loaded scryer.core.config.Config."""
    global DATA_ROOT, OUT_DIR, REPORTS_DIR, VENDOR_DIR, FINDINGS_DOC, WTL_URL, INSTALL_ROOT, GAME_DIR
    global BUILDS_JSON
    DATA_ROOT = Path(cfg.data_root)
    BUILDS_JSON = DATA_ROOT / "builds.json"
    OUT_DIR = DATA_ROOT / "out"
    REPORTS_DIR = DATA_ROOT / "reports"
    VENDOR_DIR = DATA_ROOT / "vendor"
    _vendor_paths()
    FINDINGS_DOC = Path(cfg.findings) if getattr(cfg, "findings", None) else None
    WTL_URL = cfg.wtl_url
    flavor = cfg.client
    if flavor is None:
        from scryer.core import winpaths
        flavor = winpaths.detect_client()
    INSTALL_ROOT = Path(flavor).parent if flavor else Path(DEFAULT_INSTALL_ROOT)
    GAME_DIR = INSTALL_ROOT / FLAVOR_DIR


def _configure_from_scryer_toml() -> None:
    """A script run on its own: read scryer.toml as the scryer CLI does."""
    if str(REPO_ROOT) not in _sys.path:
        _sys.path.insert(0, str(REPO_ROOT))
    from scryer.core import config as scryer_config
    try:
        configure(scryer_config.load())
    except scryer_config.ConfigError as exc:
        raise SystemExit(f"scryer.toml: {exc}") from None


# --- Extraction -------------------------------------------------------------

# CASC reads are IO-bound; oversubscribing thrashes the disk.
MAX_WORKERS = 8

# Reasons written to the failure log. An unreadable file is expected, not
# exceptional — log it with one of these and continue.
FAILURE_ENCRYPTED = "encrypted"
FAILURE_MISSING_KEY = "missing_key"
FAILURE_BAD_BLTE = "bad_blte"
FAILURE_UNKNOWN_FORMAT = "unknown_format"

FAILURE_REASONS = (
    FAILURE_ENCRYPTED,
    FAILURE_MISSING_KEY,
    FAILURE_BAD_BLTE,
    FAILURE_UNKNOWN_FORMAT,
)


# Scryer's in-process loader (scryer.core.datamine) sets _SCRYER_CFG before
# this module runs; a script run as a program reads scryer.toml itself.
if "_SCRYER_CFG" in globals():
    configure(globals()["_SCRYER_CFG"])
else:
    _configure_from_scryer_toml()
