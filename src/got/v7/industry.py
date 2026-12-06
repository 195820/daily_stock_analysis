"""GOT v7 industry snapshot loader.

Pure file reading of the static TDX industry files shipped in
``data/_replay/_v5_tdx_parts``:

- ``tdxhy.cfg``: GBK, ``market|code|Tcode|||Xcode`` rows.
- ``incon.dat``: GBK, ``#TDXNHY`` (T names) and ``#TDXRSHY`` (X names).

No network, no live data, no mutation of the source files.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "UNKNOWN_INDUSTRY",
    "PIT_NOTE",
    "IndustryMap",
    "load_industry_map",
]

UNKNOWN_INDUSTRY = "其他"
PIT_NOTE = "静态 tdxhy.cfg 快照，非历史 PIT；行业归属前视风险已在报告披露"

_T_SECTION = "#TDXNHY"
_X_SECTION = "#TDXRSHY"
_CODE_RE = re.compile(r"[0-9]{6}")


@dataclass(frozen=True)
class IndustryMap:
    """Static stock -> TDX industry mapping plus grouped reverse index."""

    code_to_name: dict[str, str]
    name_to_codes: dict[str, list[str]]
    source: str
    pit_note: str


def _read_gbk(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"missing TDX industry file: {path}") from exc
    return raw.decode("gbk", errors="replace")


def _parse_incon_section(text: str, section: str) -> dict[str, str]:
    """Return ``code -> name`` for one ``#TDX...`` section of ``incon.dat``."""
    names: dict[str, str] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip().lstrip("\ufeff")
        if not stripped:
            continue
        if stripped.startswith("#"):
            current = stripped if stripped in (_T_SECTION, _X_SECTION) else None
            continue
        if current != section:
            continue
        parts = stripped.split("|")
        if len(parts) < 2:
            continue
        code = parts[0].strip()
        name = parts[1].strip()
        if code and name and code not in names:
            names[code] = name
    return names


def _parse_tdxhy(text: str) -> list[tuple[str, str, str]]:
    """Return ``(code, t_code, x_code)`` rows for valid 6-digit stock codes."""
    rows: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        stripped = line.strip().lstrip("\ufeff")
        if not stripped:
            continue
        parts = stripped.split("|")
        if len(parts) < 6:
            continue
        code = parts[1].strip()
        if not _CODE_RE.fullmatch(code):
            continue
        rows.append((code, parts[2].strip(), parts[5].strip()))
    return rows


def load_industry_map(
    parts_dir: str | Path = "data/_replay/_v5_tdx_parts",
) -> IndustryMap:
    """Load the static TDX industry snapshot under ``parts_dir``.

    Name resolution order per stock: T-code name, then X-code name, then
    :data:`UNKNOWN_INDUSTRY`. ``name_to_codes`` keeps every group, including
    groups with fewer than five members; consumers apply their own size filter.
    """
    root = Path(parts_dir)
    hy_path = root / "tdxhy.cfg"
    incon_path = root / "incon.dat"

    hy_text = _read_gbk(hy_path)
    incon_text = _read_gbk(incon_path)

    t_names = _parse_incon_section(incon_text, _T_SECTION)
    x_names = _parse_incon_section(incon_text, _X_SECTION)

    code_to_name: dict[str, str] = {}
    for code, t_code, x_code in _parse_tdxhy(hy_text):
        name = t_names.get(t_code) or x_names.get(x_code) or UNKNOWN_INDUSTRY
        code_to_name[code] = name

    grouped: dict[str, list[str]] = defaultdict(list)
    for code in sorted(code_to_name):
        grouped[code_to_name[code]].append(code)

    name_to_codes = {name: grouped[name] for name in sorted(grouped)}
    source = (
        f"{hy_path.as_posix()} + {incon_path.as_posix()} "
        "(#TDXNHY T names / #TDXRSHY X names)"
    )

    return IndustryMap(
        code_to_name=dict(sorted(code_to_name.items())),
        name_to_codes=name_to_codes,
        source=source,
        pit_note=PIT_NOTE,
    )
