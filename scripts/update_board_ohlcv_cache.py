"""增量更新板块 OHLCV 缓存（`data/_replay/board_ohlcv_cache.json`）。

与 `scripts/build_board_ohlcv_cache.py` 的 800 日全量重建不同，本脚本只拉取
近期窗口（默认 30 个交易日，可用 `--days` 调整），按 `date` 与旧缓存增量合并：

- 保留旧缓存中的全部历史日期与字段（板块清单与名称以旧缓存为准）；
- 新数据按日期覆盖同一日字段或追加新日期，缺失字段保留旧值或填 `None`；
- 新数据最新日期早于旧缓存最新日期时保留旧序列，绝不回退；
- 单板拉取为空或异常时保留该板旧数据，不删除板块；
- 写入采用同目录 `.tmp` + `os.replace` 原子替换；缓存缺失或坏 JSON 时
  不覆写清空，非零退出并告警。

ECS 首次生成：若 ECS 上尚无缓存，先运行 `scripts/build_board_ohlcv_cache.py`
做一次全量首建；之后每日由 systemd timer 调用本脚本增量更新即可（路径由
`--cache` / 默认仓库内路径决定，不写死服务器路径或密钥）。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_DAYS = 30
FIELDS = ("open", "high", "low", "close", "volume", "amount", "up_count", "down_count")


class CacheFileError(RuntimeError):
    """缓存文件缺失、损坏或结构非法。"""


def _warn(message: str) -> None:
    print(f"[board_ohlcv] WARN: {message}", file=sys.stderr, flush=True)


def _normalize_date(value: Any) -> str:
    if value is None:
        return ""
    try:
        if value != value:  # NaN / NaT 自比较
            return ""
    except Exception:
        pass
    text = str(value).strip()
    if not text or text.lower() in {"nat", "nan", "none"}:
        return ""
    return text[:10]


def _normalize_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _copy_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """复制单板记录，避免合并失败/过期路径与入参共享列表。"""
    return {
        key: (list(value) if isinstance(value, list) else value)
        for key, value in record.items()
    }


def _extract_new_rows(df: Any) -> dict[str, dict[str, float | None]] | None:
    """从 DataFrame/列字典提取 {date: {field: value}}；空数据返回 None。"""
    if df is None:
        return None
    try:
        date_values = list(df["date"])
    except Exception:
        return None
    if not date_values:
        return None

    columns: dict[str, list[Any]] = {}
    for field in FIELDS:
        try:
            if field in df:
                columns[field] = list(df[field])
        except Exception:
            continue

    rows: dict[str, dict[str, float | None]] = {}
    for index, raw_date in enumerate(date_values):
        date_text = _normalize_date(raw_date)
        if not date_text:
            continue
        row: dict[str, float | None] = {}
        for field, values in columns.items():
            value = values[index] if index < len(values) else None
            row[field] = _normalize_number(value)
        rows[date_text] = row
    return rows or None


def _merge_record(
    prev: Mapping[str, Any],
    df: Any,
) -> tuple[dict[str, Any], str]:
    """合并单板数据，返回 (记录, 状态)；状态为 updated / stale / empty。"""
    new_rows = _extract_new_rows(df)
    if not new_rows:
        return _copy_record(prev), "empty"

    old_dates_raw = prev.get("dates")
    old_date_list = old_dates_raw if isinstance(old_dates_raw, list) else []
    old_dates: list[str] = []
    old_by_date: dict[str, dict[str, Any]] = {}

    known = {"dates", *FIELDS}
    extra_list_fields = [
        key
        for key, value in prev.items()
        if key not in known and isinstance(value, list)
    ]
    field_keys = [*FIELDS, *extra_list_fields]
    for index, raw_date in enumerate(old_date_list):
        date_text = _normalize_date(raw_date)
        if not date_text:
            continue
        if date_text not in old_by_date:
            old_dates.append(date_text)
            old_by_date[date_text] = {}
        bucket = old_by_date[date_text]
        for field in field_keys:
            values = prev.get(field)
            if isinstance(values, list) and index < len(values):
                bucket[field] = values[index]

    old_latest = max(old_dates) if old_dates else None
    new_latest = max(new_rows)
    if old_latest is not None and new_latest < old_latest:
        return _copy_record(prev), "stale"

    merged_dates = sorted(set(old_dates) | set(new_rows))
    merged: dict[str, Any] = dict(prev)
    merged["dates"] = merged_dates
    for field in field_keys:
        values: list[Any] = []
        for date_text in merged_dates:
            old_value = old_by_date.get(date_text, {}).get(field)
            if field in FIELDS and date_text in new_rows:
                new_value = new_rows[date_text].get(field)
                values.append(new_value if new_value is not None else old_value)
            else:
                values.append(old_value)
        merged[field] = values
    return merged, "updated"


def merge_board_record(prev: Mapping[str, Any], df: Any) -> dict[str, Any]:
    """纯函数：按日期把新拉取数据合并进单板旧记录。"""
    record, _status = _merge_record(prev, df)
    return record


def _load_cache(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        raise CacheFileError(
            f"缓存文件不存在: {path}；ECS 首次请先运行 scripts/build_board_ohlcv_cache.py 生成"
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CacheFileError(f"缓存文件读取/解析失败: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise CacheFileError(f"缓存 JSON 顶层必须为对象: {path}")
    for code, record in payload.items():
        if not isinstance(record, dict):
            raise CacheFileError(f"缓存板块 {code} 记录格式非法: {path}")
        if "dates" in record and not isinstance(record["dates"], list):
            raise CacheFileError(f"缓存板块 {code} dates 格式非法: {path}")
        for field in FIELDS:
            if field in record and not isinstance(record[field], list):
                raise CacheFileError(f"缓存板块 {code} {field} 格式非法: {path}")
    return payload


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """同目录临时文件 + os.replace 原子替换，失败时清理 tmp 且不损坏旧档。"""
    data = json.dumps(payload, ensure_ascii=False)
    tmp = path.with_name(f"{path.name}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _default_fetcher(days: int) -> Callable[[str], Any]:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from data_provider.base import DataFetcherManager

    manager = DataFetcherManager()

    def fetch(code: str) -> Any:
        return manager.get_board_kline(code, "concept", days)

    return fetch


def update_cache(
    cache_path: str | os.PathLike[str] = DEFAULT_CACHE,
    *,
    days: int = DEFAULT_DAYS,
    fetch: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """增量更新缓存文件并返回统计；缓存缺失/损坏时抛出 CacheFileError 且不改文件。

    ``fetch(code)`` 可注入用于离线测试/替换数据源，需返回含 ``date`` 列及
    OHLCV 列的 DataFrame（或同形列字典）；未提供时懒加载 DataFetcherManager。
    """
    if days <= 0:
        raise ValueError("days 必须为正整数")
    path = Path(cache_path)
    payload = _load_cache(path)
    fetch_fn = fetch if fetch is not None else _default_fetcher(days)

    out: dict[str, dict[str, Any]] = {}
    stats: dict[str, Any] = {
        "total": len(payload),
        "updated": 0,
        "stale": 0,
        "failed": 0,
        "written": False,
    }
    for code, prev in sorted(payload.items()):
        try:
            df = fetch_fn(code)
        except Exception as exc:  # noqa: BLE001
            _warn(f"{code} 拉取异常，保留旧序列: {exc}")
            out[code] = _copy_record(prev)
            stats["failed"] += 1
            continue
        record, status = _merge_record(prev, df)
        if status == "updated":
            stats["updated"] += 1
        elif status == "stale":
            _warn(f"{code} 新数据最新日期早于旧缓存，保留旧序列")
            stats["stale"] += 1
        else:
            _warn(f"{code} 拉取为空，保留旧序列")
            stats["failed"] += 1
        out[code] = record

    if stats["updated"] > 0:
        _atomic_write_json(path, out)
        stats["written"] = True
    return stats


def main(
    argv: list[str] | None = None,
    *,
    fetch: Callable[[str], Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="增量更新板块 OHLCV 缓存")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="缓存文件路径")
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"拉取近期交易日窗口（默认 {DEFAULT_DAYS}）",
    )
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    try:
        stats = update_cache(args.cache, days=args.days, fetch=fetch)
    except (CacheFileError, ValueError) as exc:
        _warn(str(exc))
        return 1
    except Exception as exc:  # noqa: BLE001
        _warn(f"增量更新失败: {exc}")
        return 1

    print(
        f"done total={stats['total']} updated={stats['updated']} "
        f"stale={stats['stale']} failed={stats['failed']} written={stats['written']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
