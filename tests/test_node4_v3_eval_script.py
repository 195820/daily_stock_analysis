# -*- coding: utf-8 -*-
"""Node 4 v3.0 观察期盲评采样脚本回归测试。"""

from __future__ import annotations

import csv
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "eval_node4_v3_observational.py"
_SPEC = importlib.util.spec_from_file_location("eval_node4_v3_observational_ut", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mod)


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _entry(index: int, day: date, extra: dict | None = None) -> dict:
    payload = {
        "title": f"催化事件{day.isoformat()}-{index}",
        "summary": f"事件摘要{index}",
    }
    if extra:
        payload.update(extra)
    return payload


def _write_day(
    got_dir: Path,
    day: date,
    entries: list[dict],
    *,
    kind: str = "trace",
    metadata: dict | None = None,
) -> None:
    day_dir = got_dir / day.strftime("%Y%m%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    if kind == "news":
        payload = {
            "fast_catalysts": entries,
            "node4_v3_meta": metadata or {"version": "v3", "as_of": day.isoformat()},
        }
        (day_dir / "news.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    else:
        payload = {
            "version": "v3",
            "as_of": day.isoformat(),
            "metadata": metadata or {"as_of": day.isoformat()},
            "fast_catalysts": entries,
        }
        (day_dir / "node4_v3_trace.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _patch_weekdays(monkeypatch) -> None:
    monkeypatch.setattr(mod, "is_trading_day", lambda day: day.weekday() < 5)


def test_fixed_75_roll_forward_no_duplicates(tmp_path, monkeypatch, capsys):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 1, 5), 17)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"

    _write_day(got_dir, days[2], [])  # 空日：顺延到后续可用交易日补齐
    for index, day in enumerate(days):
        if index == 2:
            continue
        entries = [_entry(i, day) for i in range(5)]
        if index == 4:
            # 与首日 Top1 同题：必须去重，本日仅贡献 4 条
            entries[0] = {"title": _entry(0, days[0])["title"], "summary": "重复标题"}
        _write_day(got_dir, day, entries, kind="news" if index == 1 else "trace")

    rc = mod.main(
        [
            "--start",
            days[0].isoformat(),
            "--end",
            days[14].isoformat(),
            "--got-daily-dir",
            str(got_dir),
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    assert summary["target_samples"] == 75
    assert summary["sample_count"] == 75
    assert summary["shortfall"] == 0
    assert summary["duplicate_titles_skipped"] >= 1
    assert summary["extension_days_used"]  # 空日/去重导致顺延到窗口外

    rows = _read_rows(out_dir / "samples.csv")
    assert len(rows) == 75
    titles = [row["title"] for row in rows]
    assert len(set(titles)) == 75
    sample_dates = {row["date"] for row in rows}
    assert days[2].isoformat() not in sample_dates
    assert len({row["sample_id"] for row in rows}) == 75


def test_sample_csv_is_blinded_and_metadata_read(tmp_path, monkeypatch, capsys):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 2, 2), 15)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"

    forbidden = {
        "v3_priority_score": 0.88,
        "magnitude": "L4",
        "magnitude_tier": "L4",
        "relevance": "direct",
        "relevance_tier": "direct",
        "score": 0.99,
        "tier": "L4",
    }
    for index, day in enumerate(days):
        entries = [
            _entry(i, day, extra=forbidden)
            for i in range(5)
        ]
        _write_day(
            got_dir,
            day,
            entries,
            kind="news" if index == 0 else "trace",
            metadata={"as_of": day.isoformat(), "feed_diagnostics": {"cls": "ok"}},
        )

    rc = mod.main(
        [
            "--start",
            days[0].isoformat(),
            "--end",
            days[-1].isoformat(),
            "--got-daily-dir",
            str(got_dir),
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    raw = (out_dir / "samples.csv").read_text(encoding="utf-8")
    header = raw.splitlines()[0]
    assert header == "sample_id,date,title,summary"
    for token in forbidden:
        assert token not in raw
    assert summary["metadata"][days[0].isoformat()]["node4_v3_meta"]["feed_diagnostics"] == {
        "cls": "ok"
    }
    assert summary["metadata"][days[1].isoformat()]["metadata"]["feed_diagnostics"] == {
        "cls": "ok"
    }

    rows = _read_rows(out_dir / "samples.csv")
    assert len(rows) == 75
    assert list(rows[0].keys()) == ["sample_id", "date", "title", "summary"]


def test_ratings_csv_grade_counts_and_fixed_denominator_75(tmp_path, monkeypatch, capsys):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 3, 2), 15)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"
    for day in days:
        _write_day(got_dir, day, [_entry(i, day) for i in range(5)])

    base_args = [
        "--start",
        days[0].isoformat(),
        "--end",
        days[-1].isoformat(),
        "--got-daily-dir",
        str(got_dir),
        "--output-dir",
        str(out_dir),
    ]
    assert mod.main([*base_args, "--write-template"]) == 0
    capsys.readouterr()
    rows = _read_rows(out_dir / "samples.csv")
    template_rows = _read_rows(out_dir / "ratings_template.csv")
    assert len(template_rows) == 75
    assert list(template_rows[0].keys()) == ["sample_id", "rating", "reviewer", "note"]

    ratings_path = tmp_path / "ratings.csv"
    with ratings_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["sample_id", "rating", "reviewer", "note"])
        grades = ["A"] * 4 + ["B"] * 3 + ["C"] * 3
        for row, grade in zip(rows[: len(grades)], grades):
            writer.writerow([row["sample_id"], grade, "reviewer", ""])
        writer.writerow(["unknown_sample_id", "A", "reviewer", "未知样本"])
        writer.writerow([rows[10]["sample_id"], "D", "reviewer", "非法档位"])

    rc = mod.main([*base_args, "--ratings", str(ratings_path)])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    ratings = summary["ratings"]
    assert ratings["grade_counts"] == {"A": 4, "B": 3, "C": 3}
    assert ratings["total"] == 10
    assert ratings["invalid"] == 1
    assert ratings["unknown_sample_ids"] == 1
    assert ratings["denominator"] == 75
    assert ratings["c_rate"] == pytest.approx(3 / 75)
    assert summary["c_rate"] == pytest.approx(3 / 75)


def test_ratings_json_lowercase_and_invalid_ignored(tmp_path, monkeypatch, capsys):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 4, 6), 1)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"
    _write_day(got_dir, days[0], [_entry(i, days[0]) for i in range(5)])

    base_args = [
        "--start",
        days[0].isoformat(),
        "--end",
        days[0].isoformat(),
        "--got-daily-dir",
        str(got_dir),
        "--output-dir",
        str(out_dir),
    ]
    assert mod.main(base_args) == 0
    capsys.readouterr()
    rows = _read_rows(out_dir / "samples.csv")

    ratings_path = tmp_path / "ratings.json"
    ratings_path.write_text(
        json.dumps(
            {
                "ratings": [
                    {"sample_id": rows[0]["sample_id"], "rating": "c"},
                    {"sample_id": rows[1]["sample_id"], "rating": "B"},
                    {"sample_id": rows[2]["sample_id"], "rating": "X"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc = mod.main([*base_args, "--ratings", str(ratings_path)])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    ratings = summary["ratings"]
    assert ratings["grade_counts"] == {"A": 0, "B": 1, "C": 1}
    assert ratings["total"] == 2
    assert ratings["invalid"] == 1
    assert ratings["denominator"] == 5
    assert ratings["c_rate"] == pytest.approx(1 / 5)


def test_insufficient_samples_reports_honest_shortfall(tmp_path, monkeypatch, capsys):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 5, 4), 3)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"
    _write_day(got_dir, days[0], [_entry(i, days[0]) for i in range(2)])
    _write_day(got_dir, days[1], [])
    # days[2] 缺失

    rc = mod.main(
        [
            "--start",
            days[0].isoformat(),
            "--end",
            days[2].isoformat(),
            "--got-daily-dir",
            str(got_dir),
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    assert summary["target_samples"] == 15
    assert summary["sample_count"] == 2
    assert summary["shortfall"] == 13
    rows = _read_rows(out_dir / "samples.csv")
    assert len(rows) == 2
    assert len({row["title"] for row in rows}) == 2


def test_no_ratings_mode_creates_samples_and_template_with_default_window(
    tmp_path, monkeypatch, capsys
):
    _patch_weekdays(monkeypatch)
    days = _weekdays(date(2026, 6, 1), 15)
    got_dir = tmp_path / "got_daily"
    out_dir = tmp_path / "out"
    for day in days:
        _write_day(got_dir, day, [_entry(i, day) for i in range(5)])

    rc = mod.main(
        [
            "--end",
            days[-1].isoformat(),
            "--got-daily-dir",
            str(got_dir),
            "--output-dir",
            str(out_dir),
            "--write-template",
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    assert summary["window"]["start"] == days[0].isoformat()
    assert summary["window"]["end"] == days[-1].isoformat()
    assert summary["target_days"] == 15
    assert summary["target_samples"] == 75
    assert summary["sample_count"] == 75
    assert summary["shortfall"] == 0
    assert summary["ratings"] is None
    assert "c_rate" not in summary
    assert (out_dir / "samples.csv").exists()
    assert (out_dir / "ratings_template.csv").exists()
    assert len(_read_rows(out_dir / "samples.csv")) == 75
    assert len(_read_rows(out_dir / "ratings_template.csv")) == 75
