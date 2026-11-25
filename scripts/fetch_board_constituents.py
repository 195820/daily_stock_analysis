# -*- coding: utf-8 -*-
"""抓取「个股 → 板块」成分表（东财 push2），产出 board_constituents 可读的 CSV。

背景：push2 从服务器侧是**时通时断**（实测同一端点第 1 次 ConnectionError、第 2 次成功），
不是硬封锁。故本脚本用「多主机 × 多轮退避重试 + 断点续抓」，一次抓完长期复用。

两种用法：

1) 直接抓（默认，推荐）
   python scripts/fetch_board_constituents.py --kinds industry,concept
   → data/board_constituents/industry_em.csv / concept_em.csv
   断点续抓：已抓过的板块记在 .progress_<kind>.json，重跑自动跳过。

2) 浏览器手动抓（脚本自己抓不动时）
   python scripts/fetch_board_constituents.py --urls --kinds industry,concept
   → 打印板块列表 URL；把浏览器返回的 JSON 存成 boards_industry.json
   python scripts/fetch_board_constituents.py --urls --board BK0475,BK0447
   → 打印成分 URL；把返回存成 members_BK0475.json …放进同一目录
   python scripts/fetch_board_constituents.py --from-saved data/board_constituents/_saved

产出列：板块名称,板块代码,股票代码,股票名称,板块类型（`src/got/board_constituents.py` 直接可读）
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logger = logging.getLogger("fetch_board_constituents")

HOSTS = ("https://push2.eastmoney.com", "https://push2delay.eastmoney.com")
BOARD_FS = {"industry": "m:90+t:2", "concept": "m:90+t:3"}
FIELDS = "f12,f14"
PAGE_SIZE = 100
RETRY_ATTEMPTS = 5
BACKOFF_BASE = 1.5
DEFAULT_OUT_DIR = Path("data/board_constituents")
URL_TEMPLATE = "{host}/api/qt/clist/get?pn={pn}&pz={pz}&po=0&np=1&fltt=2&invt=2&fid=f12&fields=f12,f14&fs={fs}"


# =============================================================================
# HTTP
# =============================================================================

def _request_json(url: str, params: dict[str, Any], *, attempts: int = RETRY_ATTEMPTS) -> Optional[dict]:
    """带多主机、多轮退避的 GET；全部失败返回 None（不抛，交由调用方记失败板块）。"""
    from data_provider.em_rate_limiter import em_get

    last_error: Optional[Exception] = None
    for attempt in range(attempts):
        host = HOSTS[attempt % len(HOSTS)]
        try:
            full_url = url.format(host=host, **params)
            response = em_get(full_url, timeout=10)
            return response.json()
        except Exception as exc:  # noqa: BLE001 —— 网络抖动统一重试
            last_error = exc
            wait = BACKOFF_BASE * (attempt + 1)
            logger.warning(f"请求失败（第 {attempt + 1}/{attempts} 次, {host.split('//')[1]}）：{exc}；{wait:.1f}s 后重试")
            time.sleep(wait)
    logger.error(f"请求彻底失败：{last_error}")
    return None


def _rows(payload: Optional[dict]) -> list[dict]:
    if not payload:
        return []
    data = payload.get("data") or {}
    return list(data.get("diff") or [])


def _fetch_all(fs: str, *, page_size: int = PAGE_SIZE, max_rows: int = 5000, delay: float = 0.0) -> list[dict]:
    """按 fs 分页拉全量（fid=f12 稳定排序，避免翻页重复/漏项）。"""
    collected: list[dict] = []
    page = 1
    while len(collected) < max_rows:
        payload = _request_json(
            URL_TEMPLATE,
            {"pn": str(page), "pz": str(page_size), "fs": fs},
        )
        rows = _rows(payload)
        if not rows:
            break
        collected.extend(rows)
        total = ((payload or {}).get("data") or {}).get("total")
        if isinstance(total, int) and len(collected) >= total:
            break
        if len(rows) < page_size:
            break
        page += 1
        if delay:
            time.sleep(delay)
    return collected[:max_rows]


# =============================================================================
# 抓取
# =============================================================================

def fetch_board_list(kind: str, *, delay: float = 0.0) -> list[dict]:
    fs = BOARD_FS[kind]
    rows = _fetch_all(fs, delay=delay)
    return [
        {"code": str(row.get("f12")), "name": str(row.get("f14"))}
        for row in rows
        if row.get("f12") and row.get("f14")
    ]


def fetch_members(board_code: str, *, delay: float = 0.0) -> list[dict]:
    rows = _fetch_all(f"b:{board_code}", page_size=200, delay=delay)
    return [
        {"code": str(row.get("f12")), "name": str(row.get("f14"))}
        for row in rows
        if row.get("f12")
    ]


def _load_progress(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        return set()


def _save_progress(path: Path, done: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(done), ensure_ascii=False), encoding="utf-8")


CSV_HEADER = ["板块名称", "板块代码", "股票代码", "股票名称", "板块类型"]


def _append_rows(path: Path, rows: Iterable[dict]) -> int:
    """逐板块增量追加（中途被杀也不丢已抓数据；BOM 只在建文件时写一次）。"""
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists() or path.stat().st_size == 0
    count = 0
    with path.open("a", encoding="utf-8-sig" if is_new else "utf-8", newline="") as handle:
        writer = csv.writer(handle)
        if is_new:
            writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow([row["board_name"], row["board_code"], row["code"],
                             row.get("name", ""), row["board_type"]])
            count += 1
    return count


def _write_csv(path: Path, rows: Iterable[dict]) -> int:
    """整表重写（`--from-saved` 用）。"""
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow([row["board_name"], row["board_code"], row["code"],
                             row.get("name", ""), row["board_type"]])
            count += 1
    return count


def dedupe_csv(path: Path) -> tuple[int, int]:
    """按 (板块代码, 股票代码) 去重，原地重写。返回 (保留行数, 丢弃行数)。

    需要它是因为「重跑 / 并发」都可能把同一板块的行追加两次（模式 `a` 不去重）。
    """
    import csv

    if not path.exists() or not path.stat().st_size:
        return (0, 0)
    seen: set[tuple[str, str]] = set()
    kept: list[list[str]] = []
    dropped = 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            key = (str(row.get("板块代码") or "").strip(), str(row.get("股票代码") or "").strip())
            if not key[0] or not key[1] or key in seen:
                dropped += 1
                continue
            seen.add(key)
            kept.append([row.get("板块名称", ""), key[0], key[1],
                         row.get("股票名称", ""), row.get("板块类型", "unknown")])
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        writer.writerows(kept)
    tmp.replace(path)
    return (len(kept), dropped)


def boards_in_csv(path: Path) -> set[str]:
    """已有 CSV 里的板块代码集合（与进度文件取并集，防「写了数据但没来得及记进度」）。"""
    import csv

    if not path.exists() or not path.stat().st_size:
        return set()
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return {str(row.get("板块代码") or "").strip()
                    for row in csv.DictReader(handle) if row.get("板块代码")}
    except (OSError, UnicodeDecodeError):
        return set()


def run_fetch(
    kinds: list[str],
    *,
    out_dir: Path = DEFAULT_OUT_DIR,
    delay: float = 0.0,
    max_boards: Optional[int] = None,
    board_codes: Optional[list[str]] = None,
    resume: bool = True,
) -> dict[str, int]:
    """抓取并落 CSV；返回 {kind: 行数}。单板块失败不中断整体。"""
    results: dict[str, int] = {}
    for kind in kinds:
        progress_path = out_dir / f".progress_{kind}.json"
        out_path = out_dir / f"{kind}_em.csv"
        done = set()
        if resume:
            # 双保险：进度文件 ∪ CSV 已有板块（被杀在「写行」与「记进度」之间时不重复抓）
            done = _load_progress(progress_path) | boards_in_csv(out_path)
        if board_codes:
            boards = [{"code": code, "name": ""} for code in board_codes]
        else:
            boards = fetch_board_list(kind, delay=delay)
            if not boards:
                logger.error(f"[{kind}] 板块列表拉取失败（push2 全部重试耗尽）；可改用 --urls 手动抓")
                results[kind] = 0
                continue
        logger.info(f"[{kind}] 板块数 {len(boards)}，已完成 {len(done)}")
        if max_boards:
            boards = boards[:max_boards]

        written = 0
        failed: list[str] = []
        for index, board in enumerate(boards, 1):
            code = board["code"]
            if code in done:
                continue
            members = fetch_members(code, delay=delay)
            if not members:
                failed.append(f"{code}({board.get('name', '')})")
                logger.warning(f"[{kind}] {code} {board.get('name', '')} 成分为空/失败，跳过")
                continue
            written += _append_rows(out_path, [
                {"board_name": board.get("name") or code, "board_code": code,
                 "code": member["code"], "name": member.get("name", ""),
                 "board_type": kind}
                for member in members
            ])
            done.add(code)
            _save_progress(progress_path, done)
            if index % 10 == 0:
                logger.info(f"[{kind}] 进度 {index}/{len(boards)}，累计 {written} 行")
            if delay:
                time.sleep(delay)

        kept, dropped = dedupe_csv(out_path)
        if dropped:
            logger.info(f"[{kind}] 去重：保留 {kept} 行，丢弃重复 {dropped} 行")
        results[kind] = written
        if written:
            logger.info(f"[{kind}] 本轮追加 {written} 行 → {out_path}" + (
                f"（失败板块 {len(failed)}: {failed[:5]}）" if failed else ""
            ))
        else:
            logger.warning(f"[{kind}] 本轮无新行（可能全部已完成，见 {progress_path}）")
    return results


# =============================================================================
# 手动模式：打印 URL / 解析浏览器保存的响应
# =============================================================================

def print_urls(*, kinds: Optional[list[str]] = None, board_codes: Optional[list[str]] = None) -> None:
    host = HOSTS[0]
    if kinds:
        for kind in kinds:
            for pn in (1, 2, 3, 4, 5):
                print(URL_TEMPLATE.format(host=host, pn=pn, pz=PAGE_SIZE,
                                          fs=BOARD_FS[kind]).replace("&fid=f12", "&fid=f12"))
            print(f"# ↑ {kind} 板块列表；保存每一页响应的 JSON（合并 diff 数组即可），"
                  f"命名 boards_{kind}.json 或 boards_{kind}_{pn}.json")
    for code in board_codes or []:
        print(URL_TEMPLATE.format(host=host, pn=1, pz=200, fs=f"b:{code}"))
        print(f"# ↑ {code} 成分股；保存为 members_{code}.json")


def run_from_saved(saved_dir: Path, *, out_dir: Path = DEFAULT_OUT_DIR) -> dict[str, int]:
    """解析浏览器保存的 push2 响应（boards_*.json / members_*.json）→ CSV。"""
    results: dict[str, int] = {}
    board_names: dict[str, tuple[str, str]] = {}  # code -> (name, kind)
    for kind in BOARD_FS:
        for path in sorted(saved_dir.glob(f"boards_{kind}*.json")):
            for row in _rows(json.loads(path.read_text(encoding="utf-8"))):
                if row.get("f12") and row.get("f14"):
                    board_names[str(row["f12"])] = (str(row["f14"]), kind)

    by_kind: dict[str, list[dict]] = {kind: [] for kind in BOARD_FS}
    for path in sorted(saved_dir.glob("members_*.json")):
        code = path.stem.replace("members_", "")
        name, kind = board_names.get(code, (code, "unknown"))
        for row in _rows(json.loads(path.read_text(encoding="utf-8"))):
            if not row.get("f12"):
                continue
            by_kind.setdefault(kind, []).append({
                "board_name": name, "board_code": code, "code": str(row["f12"]),
                "name": str(row.get("f14") or ""), "board_type": kind,
            })

    for kind, rows in by_kind.items():
        if not rows:
            continue
        out_path = out_dir / f"{kind}_em.csv"
        results[kind] = _write_csv(out_path, rows)
        logger.info(f"[{kind}] 从保存的响应写出 {results[kind]} 行 → {out_path}")
    return results


# =============================================================================
# CLI
# =============================================================================

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="抓取个股→板块成分表（东财 push2，断点续抓）")
    parser.add_argument("--kinds", default="industry,concept", help="industry,concept（默认两者）")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--delay", type=float, default=0.8, help="每个板块之间的间隔秒数（默认 0.8）")
    parser.add_argument("--max-boards", type=int, default=None, help="只抓前 N 个板块（试跑用）")
    parser.add_argument("--board", default=None, help="只抓指定板块代码，逗号分隔（如 BK0475,BK0447）")
    parser.add_argument("--no-resume", action="store_true", help="忽略进度文件，从头抓")
    parser.add_argument("--urls", action="store_true", help="只打印浏览器可用 URL，不抓取")
    parser.add_argument("--from-saved", default=None, help="解析浏览器保存的响应对应目录")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    out_dir = Path(args.out_dir)
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]

    if args.urls:
        print_urls(kinds=kinds, board_codes=[b.strip() for b in (args.board or "").split(",") if b.strip()])
        return 0
    if args.from_saved:
        results = run_from_saved(Path(args.from_saved), out_dir=out_dir)
        print(f"完成：{results}")
        return 0 if any(results.values()) else 1

    results = run_fetch(
        kinds, out_dir=out_dir, delay=args.delay, max_boards=args.max_boards,
        board_codes=[b.strip() for b in (args.board or "").split(",") if b.strip()] or None,
        resume=not args.no_resume,
    )
    print(f"完成：{results}")
    for kind, written in results.items():
        if written:
            print(f"  校验：python -m src.got.board_constituents --input {out_dir / f'{kind}_em.csv'}")
    return 0 if any(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
