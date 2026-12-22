"""`scryer sim build`: the wowsims/forever checkout and the bisrun harness, in data_root.

    scryer sim build --setup-toolchains   # first time: Go, protoc, protoc-gen-go
    scryer sim build                      # check out the pin, build what is stale
    scryer sim build --check              # report state, build nothing
    scryer sim build --force              # rebuild everything

Everything is written under data_root/sim/ (paths.py): toolchains in
vendor/toolchains/ (Go, protoc, protoc-gen-go, GOPATH, GOCACHE), the checkout
in vendor/forever/, the harness build copy in build/bisrun/, the binary in
bin/. Nothing is installed system-wide. --setup-toolchains downloads the
zips pins.py names and refuses any file whose sha256 differs from the pin.

The checkout is never patched: protoc writes its generated
sim/core/proto/*.pb.go there, which upstream does not track. The harness
source ships in bisrun/ next to this file; the build copies it to
build/bisrun/, where its go.mod's `replace ../../vendor/forever` names the
checkout.

bin/build_info.json records the sim sha and the sha256 of the sim's item
database. When either changes, the cached item pool is deleted and sim results
simmed on the old values read as stale.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import pins
from .paths import BISRUN_SRC, EXE, SimPaths

BISRUN_FILES = ("main.go", "bulk.go", "weights.go", "go.mod", "go.sum")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BuildError(RuntimeError):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


class Builder:
    def __init__(self, p: SimPaths, log=print):
        self.p = p
        self.log = log
        tc = p.toolchains
        self.go = tc / "go" / "bin" / f"go{EXE}"
        self.protoc = tc / "protoc" / "bin" / f"protoc{EXE}"
        self.protoc_gen_go = tc / "bin" / f"protoc-gen-go{EXE}"
        self.dl = tc / "_dl"

    # --- toolchains -----------------------------------------------------------

    def go_env(self) -> dict:
        """Environment for every go/protoc call: data_root paths, no user config."""
        tc = self.p.toolchains
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(self.go.parent), str(self.protoc_gen_go.parent),
                                       str(self.protoc.parent), env.get("PATH", "")])
        env.update({
            "GOPATH": str(tc / "gopath"),
            "GOCACHE": str(tc / "gocache"),
            "GOBIN": str(self.protoc_gen_go.parent),
            "GOENV": str(tc / "goenv"),
            "GOTOOLCHAIN": "local",     # the pinned Go, never a silent download
            "GOTELEMETRY": "off",
            "CGO_ENABLED": "0",
        })
        return env

    def fetch(self, spec: dict) -> Path:
        self.dl.mkdir(parents=True, exist_ok=True)
        path = self.dl / spec["name"]
        if not path.exists() or sha256(path) != spec["sha256"]:
            self.log(f"  downloading {spec['url']}")
            tmp = path.with_suffix(".part")
            with urllib.request.urlopen(spec["url"], timeout=600) as r, open(tmp, "wb") as fh:
                shutil.copyfileobj(r, fh)
            tmp.replace(path)
        got = sha256(path)
        if got != spec["sha256"]:
            path.unlink()
            raise BuildError(f"{spec['name']}: sha256 {got} does not match the pinned "
                             f"{spec['sha256']}; refusing it")
        return path

    def setup_toolchains(self) -> None:
        if os.name != "nt":
            raise BuildError("--setup-toolchains pins the Windows zips; on another OS install "
                             f"Go {pins.GO_VERSION}, protoc {pins.PROTOC_VERSION} and "
                             f"protoc-gen-go {pins.PROTOC_GEN_GO_VERSION} onto PATH")
        tc = self.p.toolchains
        if self.go_version(self.go) != pins.GO_VERSION:
            self.log(f"Go {pins.GO_VERSION} -> {self.go.parent.parent}")
            unzip(self.fetch(pins.GO_ZIP), tc / "go", strip_top=True)
        if not self.protoc.exists():
            self.log(f"protoc {pins.PROTOC_VERSION} -> {self.protoc.parent.parent}")
            unzip(self.fetch(pins.PROTOC_ZIP), tc / "protoc", strip_top=False)
        if not self.protoc_gen_go.exists():
            self.log(f"protoc-gen-go {pins.PROTOC_GEN_GO_VERSION} -> {self.protoc_gen_go.parent}")
            self.run([str(self.go), "install",
                      f"google.golang.org/protobuf/cmd/protoc-gen-go@{pins.PROTOC_GEN_GO_VERSION}"],
                     cwd=tc)
        self.log("toolchains ready")

    def go_version(self, go) -> str | None:
        try:
            out = subprocess.run([str(go), "version"], capture_output=True, text=True,
                                 env=self.go_env(), timeout=60, creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"go(\d+\.\d+(?:\.\d+)?)", out)
        return m.group(1) if m else None

    def any_go_version(self) -> str | None:
        return self.go_version(self.go) or self.go_version("go")

    def run(self, cmd, cwd, capture=False) -> str:
        self.log(f"  $ {' '.join(Path(c).name if i == 0 else c for i, c in enumerate(cmd))}"
                 f"  (in {Path(cwd).name})")
        r = subprocess.run(cmd, cwd=cwd, env=self.go_env(), text=True, capture_output=capture,
                           creationflags=NO_WINDOW)
        if r.returncode != 0:
            detail = (r.stdout + r.stderr).strip()[-2000:] if capture else ""
            raise BuildError(f"{Path(cmd[0]).name} exited {r.returncode}"
                             + (f":\n{detail}" if detail else ""))
        return r.stdout if capture else ""

    # --- checkout -------------------------------------------------------------

    def git(self, *args, cwd=None) -> str:
        r = subprocess.run(["git", *args], cwd=cwd or self.p.checkout, capture_output=True,
                           text=True, creationflags=NO_WINDOW)
        if r.returncode != 0:
            raise BuildError(f"git {' '.join(args)}: {r.stderr.strip()}")
        return r.stdout.strip()

    def sim_head(self) -> str | None:
        return self.git("rev-parse", "HEAD") if (self.p.checkout / ".git").exists() else None

    def ensure_checkout(self, ref: str) -> str:
        co = self.p.checkout
        if not (co / ".git").exists():
            co.parent.mkdir(parents=True, exist_ok=True)
            self.log(f"cloning {pins.SIM_REPO_URL} -> {co}")
            self.git("clone", "--filter=blob:none", pins.SIM_REPO_URL, str(co), cwd=co.parent)
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise BuildError(f"{co} has modified tracked files; the checkout must stay "
                             "unpatched. Inspect it, then restore it with git checkout -- . "
                             "inside that folder")
        want = None
        try:
            want = self.git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except BuildError:
            pass
        if not want:
            self.git("fetch", "--quiet", "origin")
            want = self.git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if self.sim_head() != want:
            self.log(f"checking out {want[:10]}")
            self.git("checkout", "--quiet", want)
        return want

    def required_go(self) -> str:
        text = (self.p.checkout / "go.mod").read_text(encoding="utf-8")
        m = re.search(r"^go (\d+\.\d+(?:\.\d+)?)", text, re.M)
        return m.group(1) if m else "0"

    # --- build ----------------------------------------------------------------

    def gen_protos(self, force: bool) -> None:
        co = self.p.checkout
        protos = sorted((co / "proto").glob("*.proto"))
        pb = co / "sim" / "core" / "proto" / "api.pb.go"
        if not force and pb.exists() and pb.stat().st_mtime >= newest_mtime(protos):
            self.log("protos: up to date")
            return
        self.log("protos: generating")
        protoc = str(self.protoc) if self.protoc.exists() else shutil.which("protoc")
        plugin = (str(self.protoc_gen_go) if self.protoc_gen_go.exists()
                  else shutil.which("protoc-gen-go"))
        self.run([protoc, "-I=./proto", f"--plugin=protoc-gen-go={plugin}",
                  "--go_opt=Mgoogle/protobuf/descriptor.proto=google.golang.org/protobuf/types/descriptorpb",
                  "--go_out=./sim/core", *[f"./proto/{x.name}" for x in protos]], cwd=co)

    def copy_harness(self) -> bool:
        """Copy the shipped harness source to build/bisrun/; True when it changed."""
        d = self.p.build_dir
        d.mkdir(parents=True, exist_ok=True)
        changed = False
        for name in BISRUN_FILES:
            src, dst = BISRUN_SRC / name, d / name
            data = src.read_bytes()
            if not dst.exists() or dst.read_bytes() != data:
                dst.write_bytes(data)
                changed = True
        return changed

    def build(self, force: bool, sha: str) -> None:
        self.p.bin.mkdir(parents=True, exist_ok=True)
        prev = read_build_info(self.p)
        changed = self.copy_harness()
        if force or changed or prev.get("sim_sha") != sha or not self.p.bisrun.exists():
            self.log("bisrun: building")
            self.run([str(self.go), "build", "-tags=with_db", "-o", str(self.p.bisrun), "."],
                     cwd=self.p.build_dir)
        else:
            self.log("bisrun: up to date")

    def write_build_info(self, sha: str) -> dict:
        info = {
            "sim_sha": sha,
            "go": self.any_go_version(),
            "db_json_sha256": sha256(self.p.db_json),
            "db_bin_sha256": sha256(self.p.db_bin),
            "bisrun_src_sha256": source_sha256(),
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        prev = read_build_info(self.p)
        if (prev.get("sim_sha"), prev.get("db_json_sha256")) != (info["sim_sha"],
                                                                 info["db_json_sha256"]):
            if self.p.pool.exists():
                shutil.rmtree(self.p.pool)
                self.log("pool cache: invalidated (sim sha or db changed)")
        self.p.build_info.write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        return info

    # --- commands -------------------------------------------------------------

    def check(self) -> list[tuple[str, str, str]]:
        info = read_build_info(self.p)
        head = self.sim_head()
        gv = self.any_go_version()
        have_co = (self.p.checkout / "go.mod").exists()
        src_ok = info.get("bisrun_src_sha256") in (None, source_sha256())
        return [
            ("go", gv or "MISSING", f"needs >= {self.required_go()}" if have_co else ""),
            ("protoc", "ok" if self.protoc.exists() or shutil.which("protoc") else "MISSING", ""),
            ("protoc-gen-go", "ok" if self.protoc_gen_go.exists() or shutil.which("protoc-gen-go")
             else "MISSING", ""),
            ("sim checkout", head[:10] if head else "MISSING", f"pin {pins.SIM_PIN[:10]}"),
            ("bisrun", "ok" if self.p.bisrun.exists() else "MISSING",
             "" if src_ok else "STALE: the shipped harness changed, rebuild"),
            ("built from", (info.get("sim_sha") or "-")[:10],
             "STALE: rebuild" if head and info.get("sim_sha") not in (None, head) else ""),
        ]

    def run_build(self, ref: str = pins.SIM_PIN, force: bool = False,
                  setup_toolchains: bool = False) -> dict:
        if setup_toolchains:
            self.setup_toolchains()
        sha = self.ensure_checkout(ref)
        need = self.required_go()
        have = self.any_go_version()
        if not have or vtuple(have) < vtuple(need):
            raise BuildError(f"Go {have or 'not found'}; the sim's go.mod needs >= {need}. Run "
                             "scryer sim build --setup-toolchains, or install Go "
                             f"{pins.GO_VERSION} from https://go.dev/dl/", code=2)
        if not (self.protoc.exists() or shutil.which("protoc")) or not (
                self.protoc_gen_go.exists() or shutil.which("protoc-gen-go")):
            raise BuildError("protoc or protoc-gen-go not found. Run scryer sim build "
                             "--setup-toolchains", code=2)
        self.gen_protos(force)
        self.build(force, sha)
        info = self.write_build_info(sha)
        self.log(f"built sim {sha[:10]} with go {info['go']}: {self.p.bisrun}")
        return info


def health(p: SimPaths) -> tuple[str, str, dict]:
    """doctor's sim check as (status, detail, data); reads files and runs git
    and go version only, never builds.

    ok: bisrun is built from the pin, from the checkout's HEAD, from the shipped
    harness source and the checkout's item db. warn: not built, or any of those
    differ; the detail names the command that fixes it. Missing toolchains are
    named with the command that installs them; with bisrun current they do not
    make the check warn (only a rebuild needs them).
    """
    b = Builder(p, log=lambda m: None)
    info = read_build_info(p)
    sha = info.get("sim_sha")
    have_co = (p.checkout / "go.mod").exists()
    need = b.required_go() if have_co else pins.GO_VERSION
    gv = b.any_go_version()
    tools = []
    if not gv or vtuple(gv) < vtuple(need):
        tools.append(f"Go >= {need}" + (f" (found {gv})" if gv else ""))
    if not (b.protoc.exists() or shutil.which("protoc")):
        tools.append("protoc")
    if not (b.protoc_gen_go.exists() or shutil.which("protoc-gen-go")):
        tools.append("protoc-gen-go")
    cmd = "scryer sim build" + (" --setup-toolchains" if tools else "")
    git_missing = shutil.which("git") is None
    data = {"bisrun": str(p.bisrun), "built": p.bisrun.exists(), "sim_sha": sha,
            "pin": pins.SIM_PIN, "db_json_sha256": info.get("db_json_sha256"),
            "go": gv, "missing_toolchains": tools, "git": not git_missing}
    git_note = "; git is not on PATH (the build clones the sim with it)" if git_missing else ""
    if not p.bisrun.exists():
        what = "not built" if not info else f"{p.bisrun.name} missing"
        return "warn", f"{what}: run {cmd}{git_note}", data
    head = None
    if (p.checkout / ".git").exists() and not git_missing:
        try:
            head = b.sim_head()
        except BuildError:
            head = None
    data["head"] = head
    stale = []
    if sha != pins.SIM_PIN:
        stale.append(f"built from {(sha or '?')[:10]}, the pin is {pins.SIM_PIN[:10]}")
    if head and sha and head != sha:
        stale.append(f"the checkout is at {head[:10]}")
    if info.get("bisrun_src_sha256") not in (None, source_sha256()):
        stale.append("the shipped harness source changed")
    db_now = sha256(p.db_json) if p.db_json.exists() else None
    if db_now and info.get("db_json_sha256") and db_now != info["db_json_sha256"]:
        stale.append("the sim item db changed")
    db = (info.get("db_json_sha256") or "?")[:10]
    if stale:
        return "warn", f"bisrun is stale: {'; '.join(stale)}. Run {cmd}{git_note}", data
    detail = f"bisrun built from {sha[:10]} (the pin), sim item db {db}"
    if tools:
        detail += (f"; toolchains not installed ({', '.join(tools)}): a rebuild needs "
                   "scryer sim build --setup-toolchains")
    return "ok", detail + git_note, data


def read_build_info(p: SimPaths) -> dict:
    try:
        return json.loads(p.build_info.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def source_sha256() -> str:
    h = hashlib.sha256()
    for name in BISRUN_FILES:
        h.update(name.encode() + b"\0" + (BISRUN_SRC / name).read_bytes() + b"\0")
    return h.hexdigest()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unzip(zpath: Path, dest: Path, strip_top: bool) -> None:
    """Extract zpath into dest. strip_top drops the archive's single top folder."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    root = dest.resolve()
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = info.filename
            if strip_top:
                name = name.split("/", 1)[1] if "/" in name else ""
            if not name:
                continue
            target = (dest / name).resolve()
            if root not in target.parents and target != root:
                raise BuildError(f"{zpath.name}: entry {info.filename!r} escapes the target folder")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def newest_mtime(paths) -> float:
    return max((p.stat().st_mtime for p in paths), default=0)


def vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))
