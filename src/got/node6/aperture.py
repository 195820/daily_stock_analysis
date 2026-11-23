# -*- coding: utf-8 -*-
"""Node 6 v3 孔径：短名单 K=30 ∪ 持仓，硬裁剪（计划 §2.1）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class ApertureEntry:
    code: str
    name: str
    detail: Any
    source: str                     # shortlist / holdings
    shortlist_rank: Optional[int] = None


@dataclass
class Aperture:
    entries: list[ApertureEntry] = field(default_factory=list)
    shortlist_size: int = 0
    holdings_size: int = 0

    @property
    def codes(self) -> list[str]:
        return [entry.code for entry in self.entries]

    def by_code(self) -> dict[str, ApertureEntry]:
        return {entry.code: entry for entry in self.entries}


def build_aperture(
    shortlist: Iterable[Any],
    holdings_sectors: Iterable[Any] = (),
    *,
    max_candidates: Optional[int] = None,
) -> Aperture:
    """短名单为唯一超集；持仓 carve-out 只补不在短名单的行。

    不扫描 `features` 全量，不按 `lane_hint` 过滤——lane 只作下游角色标签。
    `max_candidates=None` → 硬上限 = 短名单数 + 持仓数（§2.1）。
    """
    entries: list[ApertureEntry] = []
    seen_codes: set[str] = set()
    seen_names: set[str] = set()
    shortlist_list = list(shortlist or [])
    for idx, detail in enumerate(shortlist_list):
        code = str(getattr(detail, "code", "") or "").strip()
        name = str(getattr(detail, "name", "") or "").strip()
        if not code or not name or code in seen_codes or name in seen_names:
            continue
        seen_codes.add(code)
        seen_names.add(name)
        entries.append(ApertureEntry(code, name, detail, "shortlist", idx + 1))
    shortlist_size = len(entries)
    holdings_added = 0
    for detail in holdings_sectors or ():
        code = str(getattr(detail, "code", "") or "").strip()
        name = str(getattr(detail, "name", "") or "").strip()
        if not code or not name or code in seen_codes or name in seen_names:
            continue
        seen_codes.add(code)
        seen_names.add(name)
        entries.append(ApertureEntry(code, name, detail, "holdings", None))
        holdings_added += 1
    cap = len(entries) if max_candidates is None else max(0, int(max_candidates))
    return Aperture(entries=entries[:cap], shortlist_size=shortlist_size, holdings_size=holdings_added)
