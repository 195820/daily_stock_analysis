#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Archive one date-stamped TDX PIT snapshot (block_gn.dat and peers).

Why
---
`data/_replay/_v5_tdx_parts` is a mutable cache. Concept membership changes,
and re-running the builder later silently rewrites history. Stage 3 needs a
daily PIT snapshot so a board's constituents on day T are exactly those seen
on day T.

What is written
---------------
`<out-dir>/YYYY-MM-DD/` is a complete TDX parts directory:
  block_gn.dat, block_zs.dat, block_fg.dat, block.dat,
  tdxhy.cfg, tdxzs3.cfg, tdxzs.cfg, tdxbk.cfg, incon.dat, tdxstat2.cfg
plus `_manifest.json` and, unless `--no-constituents`, the derived
`tdx_board_constituents.json` / `tdx_validation.json`.

The derived JSON is produced by the existing
`scripts/build_tdx_board_constituents.py` against the archived parts, so the
PIT snapshot is self-contained and reproducible.

Usage
-----
    python scripts/archive_pit_tdx_snapshot.py --refresh
    python scripts/archive_pit_tdx_snapshot.py --date 2026-12-08 --refresh
    python scripts/archive_pit_tdx_snapshot.py --reuse-local --date 2026-12-08

Discipline: no LLM, no `.env` key reads, no writes outside `--out-dir` and the
source cache. Network is used only by `--refresh` / missing-source downloads.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_PARTS = ROOT / "data" / "_replay" / "_v5_tdx_parts"
DEFAULT_OUT = ROOT / "data" / "pit" / "tdx"
BUILDER = ROOT / "scripts" / "build_tdx_board_constituents.py"

# The complete parts set required by build_tdx_board_constituents._parts_present.
SNAPSHOT_FILES = (
    "block_gn.dat",
    "block_zs.dat",
    "block_fg.dat",
    "block.dat",
    "tdxhy.cfg",
    "tdxzs3.cfg",
    "tdxzs.cfg",
    "tdxbk.cfg",
    "incon.dat",
    "tdxstat2.cfg",
)

MANIFEST_NAME = "_manifest.json"
CONSTITUENTS_NAME = "tdx_board_constituents.json"
VALIDATION_NAME = "tdx_validation.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def _load_builder():
    """Load the existing builder without importing it as a package."""
    spec = importlib.util.spec_from_file_location("tdx_board_builder", BUILDER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load builder: {BUILDER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _validate_date(text: str) -> str:
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise SystemExit(f"invalid --date {text!r}; expected YYYY-MM-DD") from exc


def _copy_file(source: Path, target: Path) -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, temp)
    os.replace(temp, target)
    return {
        "bytes": target.stat().st_size,
        "sha256": _sha256(target),
    }


def _build_constituents(target: Path, *, timeout: int = 900) -> None:
    """Run the existing TDX builder against the archived parts."""
    command = [
        sys.executable,
        str(BUILDER),
        "--parts-dir",
        str(target),
        "--out",
        str(target / CONSTITUENTS_NAME),
        "--validation-out",
        str(target / VALIDATION_NAME),
        "--no-em",
    ]
    result = subprocess.run(
        command,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "constituent build failed\n"
            f"command: {' '.join(command)}\n"
            f"stdout:\n{result.stdout[-4000:]}\n"
            f"stderr:\n{result.stderr[-4000:]}"
        )


def archive_snapshot(
    *,
    as_of: str,
    source_parts: Path = DEFAULT_PARTS,
    out_dir: Path = DEFAULT_OUT,
    refresh: bool = False,
    force: bool = False,
    build_constituents: bool = True,
    allow_stale: bool = False,
) -> Path:
    """Copy one complete TDX parts set into `<out_dir>/<as_of>/`.

    Returns the final directory. Existing snapshots are reused unless
    ``force=True``. ``refresh`` downloads the latest TDX files into
    ``source_parts`` first; without it a stale source cache is copied and the
    manifest records ``stale_source_possible=True``.
    """
    day = _validate_date(as_of)
    source = Path(source_parts)
    target = Path(out_dir) / day

    if target.exists() and not force:
        manifest = target / MANIFEST_NAME
        if manifest.is_file():
            print(f"[pit-tdx] reuse {target}")
            return target
        raise SystemExit(
            f"target exists without manifest: {target}; rerun with --force"
        )

    origins: dict[str, str] = {}
    refresh_error: Optional[str] = None
    if refresh:
        try:
            builder = _load_builder()
            origins = builder.acquire_parts(source, True) or {}
        except Exception as exc:  # noqa: BLE001 - surface a precise stale warning
            refresh_error = f"{type(exc).__name__}: {exc}"
            if not allow_stale:
                raise SystemExit(
                    f"TDX refresh failed: {refresh_error}; "
                    "rerun with --allow-stale to archive the current cache"
                ) from exc
    elif not source.exists():
        builder = _load_builder()
        origins = builder.acquire_parts(source, False) or {}

    missing = [name for name in SNAPSHOT_FILES if not (source / name).is_file()]
    if missing:
        if not allow_stale:
            raise SystemExit(
                f"source TDX parts incomplete: missing {missing}; "
                "remove --allow-stale or run with --refresh"
            )
        raise SystemExit(f"source TDX parts incomplete: missing {missing}")

    temp = target.with_name(
        f".{target.name}.tmp.{os.getpid()}.{datetime.now().strftime('%H%M%S')}"
    )
    if temp.exists():
        shutil.rmtree(temp)
    temp.mkdir(parents=True)

    files: dict[str, dict[str, Any]] = {}
    try:
        for name in SNAPSHOT_FILES:
            info = _copy_file(source / name, temp / name)
            info["origin"] = origins.get(name, "local_cache")
            files[name] = info
        manifest = {
            "as_of": day,
            "archived_at": datetime.now().isoformat(timespec="seconds"),
            "source_parts": str(source),
            "source_origin": origins,
            "refresh": bool(refresh),
            "refresh_error": refresh_error,
            "stale_source_possible": bool(refresh_error),
            "files": files,
            "builder": "scripts/archive_pit_tdx_snapshot.py",
        }
        _atomic_write_json(temp / MANIFEST_NAME, manifest)
    finally:
        if temp.exists() and not (temp / MANIFEST_NAME).is_file():
            shutil.rmtree(temp, ignore_errors=True)

    if target.exists():
        shutil.rmtree(target)
    os.replace(temp, target)

    if build_constituents:
        print(f"[pit-tdx] building constituents for {target}")
        _build_constituents(target)

    print(
        f"[pit-tdx] archived {day} -> {target} "
        f"files={len(SNAPSHOT_FILES)} constituents={build_constituents}"
    )
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Archive a date-stamped TDX PIT snapshot")
    parser.add_argument("--date", default=date.today().isoformat(), help="snapshot date YYYY-MM-DD")
    parser.add_argument("--parts-dir", type=Path, default=DEFAULT_PARTS, help="TDX parts cache")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT, help="snapshot root")
    parser.add_argument("--refresh", action="store_true", help="download latest TDX files first")
    parser.add_argument("--allow-stale", action="store_true", help="archive current cache if refresh fails")
    parser.add_argument("--force", action="store_true", help="overwrite an existing date directory")
    parser.add_argument("--no-constituents", action="store_true", help="skip derived JSON")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    archive_snapshot(
        as_of=args.date,
        source_parts=args.parts_dir,
        out_dir=args.out_dir,
        refresh=args.refresh,
        force=args.force,
        build_constituents=not args.no_constituents,
        allow_stale=args.allow_stale,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
