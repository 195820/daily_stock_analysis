from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got import archive

RUN_DATE = date(2026, 12, 8)


def _event(
    event_date: date,
    sector: str,
    title: str,
    *,
    impact_level: int = 2,
    confidence: float = 0.8,
    direction: str = "positive",
    category_tag: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        event_date=event_date,
        sector=sector,
        title=title,
        impact_level=impact_level,
        confidence=confidence,
        direction=direction,
        category_tag=category_tag,
    )


def _contexts(events: list[SimpleNamespace]) -> dict:
    empty = SimpleNamespace(reasoning="")
    news = SimpleNamespace(
        reasoning="",
        catalyst_calendar=SimpleNamespace(events=events, refresh_mode="full"),
    )
    return {
        "unified": None,
        "sector": empty,
        "news": news,
        "sentiment": empty,
        "market": empty,
        "capital": empty,
    }


def _render(events: list[SimpleNamespace]) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "reasoning.md"
        archive._write_reasoning_md(out, _contexts(events), RUN_DATE)
        return out.read_text(encoding="utf-8").splitlines()


def _section_lines(lines: list[str], header: str) -> list[str]:
    start = lines.index(header) + 1
    section: list[str] = []
    for line in lines[start:]:
        if not line.strip():
            break
        section.append(line)
    return section


class ArchiveCalendarDisplayTest(unittest.TestCase):
    def setUp(self) -> None:
        self.today_events = [
            _event(
                RUN_DATE,
                f"今日板块-{i:02d}",
                f"今日事件-{i:02d}",
                impact_level=3 - (i % 3),
                confidence=0.7 + (i % 4) * 0.05,
            )
            for i in range(10)
        ]
        self.future_events: list[SimpleNamespace] = []
        for i in range(10):
            self.future_events.append(
                _event(
                    RUN_DATE + timedelta(days=i + 1),
                    f"未来板块-{i:02d}",
                    f"未来事件-{i:02d}",
                )
            )
        # 同日第二条：验证按日期分组时列出该日全部事件，而非仅 Top1。
        self.future_events.append(
            _event(RUN_DATE + timedelta(days=1), "未来板块-00", "未来事件-同日第二条")
        )
        self.events = self.today_events + self.future_events
        self.lines = _render(self.events)

    def test_today_events_rendered_without_truncation(self) -> None:
        header = f"**今日（{RUN_DATE}）{len(self.today_events)} 个事件:**"
        section = _section_lines(self.lines, header)
        self.assertEqual(len(section), len(self.today_events))
        text = "\n".join(self.lines)
        for event in self.today_events:
            self.assertIn(event.title, text)
        # 第 9 条（索引越界旧截断点）必须渲染
        self.assertIn("今日事件-09", text)

    def test_future_dates_and_events_rendered_with_matching_count(self) -> None:
        header_re = re.compile(r"^\*\*未来 (\d+) 个事件（按日期，共 (\d+) 天）:\*\*$")
        header = next(line for line in self.lines if header_re.match(line))
        match = header_re.match(header)
        assert match is not None
        total, days = int(match.group(1)), int(match.group(2))
        self.assertEqual(total, len(self.future_events))
        self.assertEqual(days, 10)

        section = _section_lines(self.lines, header)
        self.assertEqual(len(section), total)
        self.assertTrue(all(line.startswith("- 2026-") for line in section))
        # 同日两条都渲染
        same_day = [line for line in section if "未来事件-同日第二条" in line or "未来事件-00" in line]
        self.assertEqual(len(same_day), 2)
        text = "\n".join(self.lines)
        for event in self.future_events:
            self.assertIn(event.title, text)
        # 第 10 个日期（旧 [:7] 截断点之外）必须渲染
        self.assertIn(str(RUN_DATE + timedelta(days=10)), text)

    def test_sector_density_rendered_without_truncation(self) -> None:
        header_re = re.compile(r"^\*\*板块催化密度（未来 2 周，共 (\d+) 个板块）:\*\*$")
        header = next(line for line in self.lines if header_re.match(line))
        match = header_re.match(header)
        assert match is not None
        sector_count = int(match.group(1))
        distinct_sectors = {event.sector for event in self.future_events}
        self.assertEqual(sector_count, len(distinct_sectors))
        self.assertEqual(sector_count, 10)

        section = _section_lines(self.lines, header)
        self.assertEqual(len(section), sector_count)
        for sector in distinct_sectors:
            self.assertIn(sector, "\n".join(section))
        # 排序末位板块（旧 [:8] 截断点之外）必须渲染
        self.assertIn("未来板块-09", "\n".join(section))


if __name__ == "__main__":
    unittest.main()
