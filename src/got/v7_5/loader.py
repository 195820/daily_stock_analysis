# -*- coding: utf-8 -*-
"""GOT v7.5 共享 13:30 只读加载器与 PIT 复权因子合并。"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd

__all__ = [
    "POST_1330_COLUMNS",
    "load_panel",
    "load_adj_factor",
    "attach_adj_factor",
]

# 这些字段由 13:30 之后的数据生成，研究入口统一丢弃，避免误用。
POST_1330_COLUMNS = (
    "ret",
    "amplitude",
    "turnover_full",
    "daily_vwap_adj",
    "entry_vwap",
    "entry_adj",
    "entry_source",
)


def load_panel(
    path: str | Path,
    *,
    end: str | None = None,
    columns: Iterable[str] | None = None,
) -> pd.DataFrame:
    """读取 v7 面板，规范日期并丢弃 13:30 后字段。"""
    panel = pd.read_parquet(path, columns=list(columns) if columns else None)
    panel["trade_date"] = panel["trade_date"].astype(str).str.slice(0, 10)
    panel["code"] = panel["code"].astype(str)
    if end is not None:
        panel = panel.loc[panel["trade_date"] <= str(end)]
    drop = [column for column in POST_1330_COLUMNS if column in panel.columns]
    return panel.drop(columns=drop).reset_index(drop=True)


def load_adj_factor(path: str | Path) -> pd.DataFrame:
    """读取 ``(code, trade_date, adj_factor)`` 级复权因子缓存。"""
    factor = pd.read_parquet(path, columns=["code", "trade_date", "adj_factor"])
    factor["code"] = factor["code"].astype(str)
    factor["trade_date"] = factor["trade_date"].astype(str).str.slice(0, 10)
    factor["adj_factor"] = pd.to_numeric(factor["adj_factor"], errors="coerce")
    return factor.drop_duplicates(["code", "trade_date"], keep="last").reset_index(
        drop=True
    )


def attach_adj_factor(panel: pd.DataFrame, factor: pd.DataFrame) -> pd.DataFrame:
    """按 ``(code, trade_date)`` 精确合并；不向前填充。"""
    frame = panel.copy()
    frame["code"] = frame["code"].astype(str)
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    return frame.merge(
        factor[["code", "trade_date", "adj_factor"]],
        on=["code", "trade_date"],
        how="left",
    )
