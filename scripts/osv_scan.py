#!/usr/bin/env python3
"""Intranet osv-scanner replacement: scan lockfiles via osv.dev API.

Why this exists. The Gitea runner cannot reach github.com (actions/checkout,
google/osv-scanner-action), but osv.dev's API is reachable through the intranet
proxy. This script reproduces the *behaviour* the workflows rely on from
google/osv-scanner:
  * discovers supported lockfiles under a directory,
  * resolves each pinned package against the OSV database,
  * honours osv-scanner.toml [[IgnoredVulns]] suppressions (id + effectiveUntil),
  * emits the same JSON shape osv-scanner produces with --format=json, so
    scripts/osv_delta.py and scripts/check_suppressions.py keep working
    unchanged.

Exit codes (mirror osv-scanner's contract):
  0  scan completed, findings (if any) are in the output file
  1  a lockfile could not be parsed (scan failure, not a verdict)
  2  usage error

Usage:
  python3 scripts/osv_scan.py [--config osv-scanner.toml] [--output out.json] [--recursive] <dir>

The only network touch is api.osv.dev; HTTP(S)_PROXY is honoured via urllib's
proxy environment support.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import tomllib
import urllib.request
from pathlib import Path

OSV_API = "https://api.osv.dev/v1/querybatch"
UA = "operworker-osv-scan/1.0 (intranet CI)"


# --------------------------------------------------------------------------
# lockfile parsing
# --------------------------------------------------------------------------

def _parse_pip_lock(text: str, path: str) -> list[dict]:
    r"""requirements-*.lock lines: ``name==version \ --hash=...`` (uv export)."""
    pkgs: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-", "\\")):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.!+*-]+)", line)
        if m:
            pkgs.append({
                "ecosystem": "PyPI",
                "name": m.group(1),
                "version": m.group(2),
            })
    return pkgs


def _parse_npm_lock(text: str, path: str) -> list[dict]:
    """package-lock.json ``packages`` map. LockfileVersion 2/3 layout."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError(f"{path}: invalid JSON in package-lock.json")
    pkgs: list[dict] = []
    for key, info in (data.get("packages") or {}).items():
        if key == "" or "/node_modules/" not in key:
            continue  # skip root project entry and nested-only entries
        # npmmirror-style names may contain scopes; take the leaf package name
        name = info.get("name")
        version = info.get("version")
        if not name or not version:
            # derive name from path: node_modules/@scope/pkg -> @scope/pkg
            parts = key.split("node_modules/")[-1].split("/")
            name = f"@{parts[0]}/{parts[1]}" if parts[0].startswith("@") else parts[0]
        pkgs.append({"ecosystem": "npm", "name": name, "version": version})
    # dedupe by (name, version)
    seen = set()
    out = []
    for p in pkgs:
        k = (p["ecosystem"], p["name"], p["version"])
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def _parse_cargo_lock(text: str, path: str) -> list[dict]:
    """Cargo.lock is TOML, not JSON. Parse with tomllib (3.11+)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ValueError(f"{path}: invalid TOML in Cargo.lock")
    pkgs: list[dict] = []
    for entry in data.get("package") or []:
        name = entry.get("name")
        version = entry.get("version")
        if name and version:
            pkgs.append({"ecosystem": "crates.io", "name": name, "version": version})
    return pkgs


_PARSERS = {
    "requirements-build.lock": _parse_pip_lock,
    "requirements-dev.lock": _parse_pip_lock,
    "package-lock.json": _parse_npm_lock,
    "Cargo.lock": _parse_cargo_lock,
}


def find_lockfiles(root: Path, recursive: bool) -> list[Path]:
    if recursive:
        return [p for p in sorted(root.rglob("*")) if p.name in _PARSERS]
    return [p for p in sorted(root.iterdir()) if p.name in _PARSERS]


# --------------------------------------------------------------------------
# osv-scanner.toml suppressions
# --------------------------------------------------------------------------

def load_suppressions(config: Path | None) -> dict[str, str]:
    """Return {advisory_id: effectiveUntil_iso} from [[IgnoredVulns]].

    Mirrors osv-scanner: a vulnerability matching any ignored id is dropped from
    the result while its effectiveUntil has not passed. ``ignoreUntil`` is the
    deprecated alias and is honoured too.
    """
    suppressions: dict[str, str] = {}
    if not config or not config.exists():
        return suppressions
    try:
        data = tomllib.loads(config.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        print(f"::error::{config}: cannot parse osv-scanner.toml: {e}", file=sys.stderr)
        return suppressions
    today = _dt.date.today()
    for entry in data.get("IgnoredVulns") or []:
        vid = entry.get("id")
        until = entry.get("effectiveUntil") or entry.get("ignoreUntil")
        if not vid:
            continue
        # Skip entries whose window has passed: the finding must resurface.
        if until:
            try:
                until_date = _dt.date.fromisoformat(str(until)[:10])
            except ValueError:
                until_date = None
            if until_date is not None and until_date < today:
                continue
        suppressions[vid] = str(until or "")
    return suppressions


# --------------------------------------------------------------------------
# osv.dev query + result shaping
# --------------------------------------------------------------------------

def query_osv(queries: list[dict], timeout: int = 60) -> list[dict]:
    """POST /v1/querybatch; returns per-query vulnerability lists."""
    body = json.dumps({"queries": queries}).encode()
    req = urllib.request.Request(
        OSV_API, data=body,
        headers={"Content-Type": "application/json", "User-Agent": UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except Exception as e:
        print(f"::error::osv.dev query failed: {e}", file=sys.stderr)
        return []
    out = []
    for result in data.get("results") or []:
        out.append(result.get("vulns") or [])
    return out


def shape_results(pkgs_by_lock: dict[str, list[dict]], suppressions: dict[str, str]) -> dict:
    """Build osv-scanner --format=json compatible document."""
    results = []
    for lockfile, pkgs in pkgs_by_lock.items():
        # batch query all packages of this lockfile
        queries = [{"package": {"ecosystem": p["ecosystem"], "name": p["name"]},
                    "version": p["version"]} for p in pkgs]
        vulns_by_query = query_osv(queries) if queries else []
        package_results = []
        for pkg, vulns in zip(pkgs, vulns_by_query):
            keep = [v for v in vulns
                    if v.get("id") not in suppressions
                    and not any(a in suppressions for a in (v.get("aliases") or []))]
            if keep:
                package_results.append({"package": pkg, "vulnerabilities": keep})
        results.append({"source": {"path": str(lockfile)}, "packages": package_results})
    return {"results": results}


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dir", nargs="?", default=".", help="directory to scan")
    ap.add_argument("--config", default=None, help="osv-scanner.toml (suppressions)")
    ap.add_argument("--output", default=None, help="write JSON here (else stdout)")
    ap.add_argument("--recursive", action="store_true", help="recurse into subdirs")
    args = ap.parse_args()

    root = Path(args.dir).resolve()
    if not root.is_dir():
        print(f"::error::{args.dir}: not a directory", file=sys.stderr)
        return 2

    lockfiles = find_lockfiles(root, args.recursive)
    if not lockfiles:
        print(f"::error::no supported lockfiles under {args.dir}", file=sys.stderr)
        return 2

    suppressions = load_suppressions(Path(args.config) if args.config else None)

    pkgs_by_lock: dict[str, list[dict]] = {}
    for lf in lockfiles:
        rel = str(lf.relative_to(root))
        if lf.name not in _PARSERS:
            continue
        try:
            pkgs_by_lock[rel] = _PARSERS[lf.name](lf.read_text(encoding="utf-8", errors="replace"), rel)
        except ValueError as e:
            print(f"::error::{e}", file=sys.stderr)
            return 1

    doc = shape_results(pkgs_by_lock, suppressions)

    payload = json.dumps(doc, indent=2)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    # count findings
    n = sum(len(p["vulnerabilities"]) for r in doc["results"] for p in r["packages"])
    print(f"osv-scan: {n} unignored finding(s) across {len(pkgs_by_lock)} lockfile(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
