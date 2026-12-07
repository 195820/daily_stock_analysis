# -*- coding: utf-8 -*-
"""Tests for the date-stamped TDX PIT snapshot archiver."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.archive_pit_tdx_snapshot import (
    MANIFEST_NAME,
    SNAPSHOT_FILES,
    archive_snapshot,
)


def _make_source(root: Path) -> Path:
    source = root / "parts"
    source.mkdir()
    for index, name in enumerate(SNAPSHOT_FILES):
        (source / name).write_bytes(f"payload-{index}-{name}".encode("utf-8"))
    return source


def test_archive_is_self_contained_and_hashed(tmp_path: Path):
    source = _make_source(tmp_path)
    out = tmp_path / "snapshots"
    target = archive_snapshot(
        as_of="2026-12-08",
        source_parts=source,
        out_dir=out,
        build_constituents=False,
    )
    assert target == out / "2026-12-08"
    assert (target / MANIFEST_NAME).exists()
    for name in SNAPSHOT_FILES:
        assert (target / name).read_bytes() == (source / name).read_bytes()
    import json

    manifest = json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["as_of"] == "2026-12-08"
    assert manifest["stale_source_possible"] is False
    assert set(manifest["files"]) == set(SNAPSHOT_FILES)
    assert all(len(info["sha256"]) == 64 for info in manifest["files"].values())


def test_archive_reuses_without_force_and_overwrites_with_force(tmp_path: Path):
    source = _make_source(tmp_path)
    out = tmp_path / "snapshots"
    target = archive_snapshot(
        as_of="2026-12-08",
        source_parts=source,
        out_dir=out,
        build_constituents=False,
    )
    marker = target / "marker.txt"
    marker.write_text("keep", encoding="utf-8")
    again = archive_snapshot(
        as_of="2026-12-08",
        source_parts=source,
        out_dir=out,
        build_constituents=False,
    )
    assert again == target
    assert marker.exists()

    archive_snapshot(
        as_of="2026-12-08",
        source_parts=source,
        out_dir=out,
        build_constituents=False,
        force=True,
    )
    assert not marker.exists()


def test_archive_rejects_incomplete_source(tmp_path: Path):
    source = tmp_path / "parts"
    source.mkdir()
    (source / SNAPSHOT_FILES[0]).write_bytes(b"x")
    with pytest.raises(SystemExit, match="incomplete"):
        archive_snapshot(
            as_of="2026-12-08",
            source_parts=source,
            out_dir=tmp_path / "snapshots",
            build_constituents=False,
        )


def test_archive_rejects_invalid_date(tmp_path: Path):
    with pytest.raises(SystemExit, match="invalid --date"):
        archive_snapshot(
            as_of="2026-13-99",
            source_parts=tmp_path,
            out_dir=tmp_path / "snapshots",
            build_constituents=False,
        )
