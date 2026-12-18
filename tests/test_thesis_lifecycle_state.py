"""B3 四态状态机单测（Node 7 v2.0 落点：``node7.holdings_review.apply_thesis_states``）

holding_thesis_snapshots.lifecycle_state: intact / drift_watch / thesis_broken / closed
覆盖：
1. 迁移回填（旧库三行证据 → closed/drift_watch/intact）+ 幂等重跑 + 新库直建列
2. 四转换路径：intact / drift_watch / thesis_broken / closed
3. 买入锚 UPSERT（同日重跑、同批重复条目、缺 symbol）
4. is_open 派生一致性：closed ↔ is_open=False
5. _all_positions 全账户合并（薄壳兼容层）

DB 策略：临时 sqlite 文件 + DatabaseManager 单例重置。
"""
import os
import sqlite3
import tempfile
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node7.holdings_review import apply_thesis_states
from src.storage import DatabaseManager, HoldingThesisRecord


@pytest.fixture()
def fresh_db():
    """独立临时库 + 单例重置，测试完清理。"""
    DatabaseManager._instance = None
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        os.remove(path)  # DatabaseManager 需要 URL 指向不存在文件以触发 create_all
    except PermissionError:
        # Windows mkstemp 句柄释放有延迟；文件存在时 create_all 仍可补建缺表
        pass
    db = DatabaseManager(db_url=f"sqlite:///{path}")
    yield db, path
    DatabaseManager._instance = None
    try:
        if os.path.exists(path):
            os.remove(path)
    except PermissionError:
        pass


def _rows(path: str):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT symbol, is_open, drift_watch_since, lifecycle_state "
            "FROM holding_thesis_snapshots ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def _insert_open(db, symbol="688598", **kw):
    record = HoldingThesisRecord(
        symbol=symbol,
        sector_name=kw.get("sector_name", "半导体"),
        family_name=kw.get("family_name", "AI 硬件"),
        entry_date=kw.get("entry_date", date(2026, 10, 9)),
        entry_price=kw.get("entry_price", 100.0),
        composite_at_entry=kw.get("composite_at_entry", 75.0),
        source=kw.get("source", "got_buy"),
        lifecycle_state=kw.get("lifecycle_state", "intact"),
        drift_watch_since=kw.get("drift_watch_since"),
        catalyst_event_id=kw.get("catalyst_event_id"),
        is_open=kw.get("is_open", True),
    )
    with db.get_session() as session:
        session.add(record)
        session.commit()
        return record.id


def _fetch(db, symbol):
    with db.get_session() as session:
        rec = (
            session.query(HoldingThesisRecord)
            .filter_by(symbol=symbol)
            .order_by(HoldingThesisRecord.id.desc())
            .first()
        )
        if rec is None:
            return None
        return {
            "lifecycle_state": rec.lifecycle_state,
            "is_open": rec.is_open,
            "drift_watch_since": rec.drift_watch_since,
            "drift_family": rec.drift_family,
            "entry_date": rec.entry_date,
            "entry_price": rec.entry_price,
            "sector_name": rec.sector_name,
            "family_name": rec.family_name,
            "source": rec.source,
            "catalyst_event_id": rec.catalyst_event_id,
        }


def _decision(symbol, state):
    return SimpleNamespace(symbol=symbol, thesis_state=state)


class TestMigrationBackfill:
    """迁移回填：旧库三行证据冲突 → 回填 + 幂等。"""

    def _make_old_db(self, path: str):
        conn = sqlite3.connect(path)
        # fixture 可能因 Windows 句柄延迟未删净：fixture 已建新表结构，先删再建旧结构
        conn.execute("DROP TABLE IF EXISTS holding_thesis_snapshots")
        conn.execute(
            """CREATE TABLE holding_thesis_snapshots (
            id INTEGER PRIMARY KEY, symbol VARCHAR(16), sector_name VARCHAR(64),
            family_name VARCHAR(64), entry_date DATE, entry_price FLOAT,
            composite_at_entry FLOAT, source VARCHAR(20),
            drift_watch_since DATE, drift_family VARCHAR(64), is_open BOOLEAN,
            created_at DATETIME, updated_at DATETIME,
            CONSTRAINT uix_holding_thesis_symbol_date UNIQUE (symbol, entry_date))"""
        )
        # 行1: open + drift_watch_since → drift_watch
        conn.execute(
            "INSERT INTO holding_thesis_snapshots (symbol, sector_name, family_name, "
            "entry_date, entry_price, source, drift_watch_since, is_open) "
            "VALUES ('688598','半导体','AI 硬件','2026-10-09',100.0,'got_buy','2026-10-15',1)"
        )
        # 行2: closed（is_open=0）→ closed
        conn.execute(
            "INSERT INTO holding_thesis_snapshots (symbol, sector_name, family_name, "
            "entry_date, entry_price, source, is_open) "
            "VALUES ('600000','银行','大金融','2026-10-10',10.0,'got_buy',0)"
        )
        # 行3: 纯净 open → intact
        conn.execute(
            "INSERT INTO holding_thesis_snapshots (symbol, sector_name, family_name, "
            "entry_date, entry_price, source, is_open) "
            "VALUES ('000001','证券','大金融','2026-10-11',11.0,'got_buy',1)"
        )
        conn.commit()
        conn.close()

    def test_backfill_three_rows(self, fresh_db):
        _, path = fresh_db
        DatabaseManager._instance = None  # 先建旧库结构
        self._make_old_db(path)
        DatabaseManager._instance = None  # 触发迁移
        DatabaseManager(db_url=f"sqlite:///{path}")
        rows = {r[0]: r[3] for r in _rows(path)}
        assert rows == {"688598": "drift_watch", "600000": "closed", "000001": "intact"}

    def test_backfill_idempotent(self, fresh_db):
        _, path = fresh_db
        DatabaseManager._instance = None
        self._make_old_db(path)
        DatabaseManager._instance = None
        DatabaseManager(db_url=f"sqlite:///{path}")
        first = _rows(path)
        DatabaseManager._instance = None
        DatabaseManager(db_url=f"sqlite:///{path}")
        assert _rows(path) == first

    def test_new_db_has_columns(self, fresh_db):
        db, path = fresh_db
        conn = sqlite3.connect(path)
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(holding_thesis_snapshots)").fetchall()]
        ledger_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(node4_board_ledger)").fetchall()]
        conn.close()
        assert "lifecycle_state" in cols
        assert "catalyst_event_id" in cols
        assert "primary_board_code" in cols
        assert "secondary_driver_codes" in cols
        assert "content_tag" in ledger_cols
        assert db is not None

    def test_primary_board_backfill_and_preserve_manual(self, fresh_db, monkeypatch):
        """旧库迁移回填 primary_board_code；未知保持 NULL；重跑不覆盖非空值。"""
        import src.got.node7.primary_board as primary_board

        _, path = fresh_db
        DatabaseManager._instance = None
        self._make_old_db(path)
        conn = sqlite3.connect(path)
        conn.execute(
            "INSERT INTO holding_thesis_snapshots (symbol, sector_name, family_name, "
            "entry_date, entry_price, source, is_open) "
            "VALUES ('000002','未知板块','其他','2026-10-12',12.0,'got_buy',1)"
        )
        conn.commit()
        conn.close()

        def fake_resolve(name, mapping):
            return "880101" if name == "半导体" else None

        monkeypatch.setattr(
            primary_board, "resolve_board_code_by_name", fake_resolve
        )
        DatabaseManager._instance = None
        DatabaseManager(db_url=f"sqlite:///{path}")

        conn = sqlite3.connect(path)
        rows = dict(conn.execute(
            "SELECT symbol, primary_board_code FROM holding_thesis_snapshots"
        ).fetchall())
        assert rows["688598"] == "880101"
        assert rows["600000"] is None
        assert rows["000002"] is None
        # 人工写入非空值后重跑迁移不得覆盖
        conn.execute(
            "UPDATE holding_thesis_snapshots SET primary_board_code='MANUAL01' "
            "WHERE symbol='688598'"
        )
        conn.commit()
        conn.close()

        def always_resolve(name, mapping):
            return "880999"

        monkeypatch.setattr(
            primary_board, "resolve_board_code_by_name", always_resolve
        )
        DatabaseManager._instance = None
        DatabaseManager(db_url=f"sqlite:///{path}")
        conn = sqlite3.connect(path)
        rows = dict(conn.execute(
            "SELECT symbol, primary_board_code FROM holding_thesis_snapshots"
        ).fetchall())
        conn.close()
        assert rows["688598"] == "MANUAL01"
        assert rows["600000"] == "880999"

    def test_old_node4_ledger_gets_content_tag(self, fresh_db):
        _, path = fresh_db
        DatabaseManager._instance = None
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE IF EXISTS node4_board_ledger")
        conn.execute(
            """CREATE TABLE node4_board_ledger (
            id INTEGER PRIMARY KEY, item_id VARCHAR(64), event_kind VARCHAR(32),
            board_code VARCHAR(16), board_name VARCHAR(64), title TEXT,
            summary TEXT, source VARCHAR(50), url VARCHAR(500),
            published_at VARCHAR(32), stock_code VARCHAR(16),
            signal_bucket VARCHAR(32), direction VARCHAR(16),
            trigger_terms TEXT, confidence FLOAT, mention_count INTEGER,
            first_seen_date DATE, last_seen_date DATE,
            created_at DATETIME, updated_at DATETIME)"""
        )
        conn.commit()
        conn.close()

        DatabaseManager._instance = None
        DatabaseManager(db_url=f"sqlite:///{path}")
        conn = sqlite3.connect(path)
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(node4_board_ledger)").fetchall()]
        conn.close()
        assert "content_tag" in cols


class TestApplyThesisStates:
    """四转换路径 + 买入锚 UPSERT（真实 apply_thesis_states）。"""

    def test_intact_clears_drift_evidence(self, fresh_db):
        db, _ = fresh_db
        _insert_open(
            db, lifecycle_state="drift_watch", drift_watch_since=date(2026, 10, 14),
        )
        result = apply_thesis_states(
            [_decision("688598", "intact")], [], date(2026, 10, 27),
        )

        assert result["updated"] == 1 and result["closed"] == 0
        row = _fetch(db, "688598")
        assert row["lifecycle_state"] == "intact"
        assert row["is_open"] is True
        assert row["drift_watch_since"] is None

    def test_drift_watch_sets_since_first_time_only(self, fresh_db):
        db, _ = fresh_db
        _insert_open(db)

        first = apply_thesis_states(
            [_decision("688598", "drift_watch")], [], date(2026, 10, 27),
        )
        assert first["updated"] == 1
        assert _fetch(db, "688598")["drift_watch_since"] == date(2026, 10, 27)

        # 已在 drift_watch：再次写入不得覆盖首次观察日
        second = apply_thesis_states(
            [_decision("688598", "drift_watch")], [], date(2026, 10, 28),
        )
        assert second["updated"] == 1
        assert _fetch(db, "688598")["drift_watch_since"] == date(2026, 10, 27)

    def test_thesis_broken_keeps_position_open(self, fresh_db):
        db, _ = fresh_db
        _insert_open(db)

        result = apply_thesis_states(
            [_decision("688598", "thesis_broken")], [], date(2026, 10, 27),
        )

        assert result["updated"] == 1 and result["closed"] == 0
        row = _fetch(db, "688598")
        assert row["lifecycle_state"] == "thesis_broken"
        assert row["is_open"] is True

    def test_closed_sets_is_open_false(self, fresh_db):
        db, _ = fresh_db
        _insert_open(db)

        result = apply_thesis_states(
            [_decision("688598", "closed")], [], date(2026, 10, 27),
        )

        assert result["updated"] == 1 and result["closed"] == 1
        row = _fetch(db, "688598")
        assert row["lifecycle_state"] == "closed"
        assert row["is_open"] is False

    def test_missing_thesis_is_not_created(self, fresh_db):
        db, _ = fresh_db
        _insert_open(db, symbol="600519")

        result = apply_thesis_states(
            [_decision("999999", "closed")], [], date(2026, 10, 27),
        )

        assert result["updated"] == 0
        assert _fetch(db, "999999") is None

    def test_invalid_state_reports_error_and_leaves_row(self, fresh_db):
        db, _ = fresh_db
        _insert_open(db)

        result = apply_thesis_states(
            [_decision("688598", "bogus")], [], date(2026, 10, 27),
        )

        assert result["updated"] == 0
        assert result["errors"] and "bogus" in result["errors"][0]
        assert _fetch(db, "688598")["lifecycle_state"] == "intact"

    def test_buy_entry_creates_intact_anchor(self, fresh_db):
        db, _ = fresh_db

        result = apply_thesis_states(
            [],
            [{
                "symbol": "300750",
                "sector_name": "锂电",
                "family_name": "新能源车",
                "entry_price": 200.0,
                "composite_at_entry": 71.5,
                "catalyst_event_id": "evt-1",
            }],
            date(2026, 10, 27),
        )

        assert result["created"] == 1 and not result["errors"]
        row = _fetch(db, "300750")
        assert row["entry_date"] == date(2026, 10, 27)
        assert row["entry_price"] == 200.0
        assert row["sector_name"] == "锂电"
        assert row["family_name"] == "新能源车"
        assert row["source"] == "got_buy"
        assert row["lifecycle_state"] == "intact"
        assert row["is_open"] is True
        assert row["catalyst_event_id"] == "evt-1"

    def test_buy_entry_same_day_upsert_updates_existing(self, fresh_db):
        db, _ = fresh_db
        as_of = date(2026, 10, 27)

        first = apply_thesis_states(
            [], [{"symbol": "300750", "sector_name": "锂电", "entry_price": 200.0}], as_of,
        )
        second = apply_thesis_states(
            [], [{"symbol": "300750", "sector_name": "动力电池",
                  "family_name": "新能源车", "entry_price": 205.0}], as_of,
        )

        assert first["created"] == 1
        assert second["created"] == 0
        with db.get_session() as session:
            assert session.query(HoldingThesisRecord).filter_by(symbol="300750").count() == 1
        row = _fetch(db, "300750")
        assert row["entry_price"] == 205.0
        assert row["sector_name"] == "动力电池"
        assert row["family_name"] == "新能源车"
        assert row["lifecycle_state"] == "intact"

    def test_duplicate_buy_entries_in_one_call_upsert(self, fresh_db):
        """同日同批重复条目：autoflush=False 也必须只落一行，后者覆盖前者。"""
        db, _ = fresh_db

        result = apply_thesis_states(
            [],
            [
                {"symbol": "300750", "sector_name": "锂电", "entry_price": 200.0},
                {"symbol": "300750", "sector_name": "动力电池", "entry_price": 208.0},
            ],
            date(2026, 10, 27),
        )

        assert result["created"] == 1
        with db.get_session() as session:
            assert session.query(HoldingThesisRecord).filter_by(symbol="300750").count() == 1
        row = _fetch(db, "300750")
        assert row["entry_price"] == 208.0
        assert row["sector_name"] == "动力电池"

    def test_buy_entry_without_symbol_reports_error(self, fresh_db):
        db, _ = fresh_db

        result = apply_thesis_states([], [{"entry_price": 10.0}], date(2026, 10, 27))

        assert result["created"] == 0
        assert result["errors"] and "symbol" in result["errors"][0]

    def test_full_lifecycle_chain(self, fresh_db):
        """完整链：intact → drift_watch → thesis_broken → closed。"""
        db, path = fresh_db
        _insert_open(db)
        as_of = date(2026, 10, 27)
        states = []

        def snap():
            states.append(_rows(path)[0][3])

        snap()  # intact
        for state in ("drift_watch", "thesis_broken", "closed"):
            apply_thesis_states([_decision("688598", state)], [], as_of)
            snap()

        assert states == ["intact", "drift_watch", "thesis_broken", "closed"]
        assert _rows(path)[0][1] == 0  # is_open 派生：closed


class TestAllPositions:
    """B1-b：_all_positions 多账户合并视图（薄壳兼容层）。"""

    def test_merge_multi_account_dedup(self):
        from src.got.nodes.portfolio_decision import PortfolioDecisionNode
        node = PortfolioDecisionNode.__new__(PortfolioDecisionNode)
        portfolio = {
            "accounts": [
                {"positions": [{"symbol": "688598", "quantity": 100},
                               {"symbol": "600000", "quantity": 200}]},
                {"positions": [{"symbol": "600000", "quantity": 300},  # 重复取先出现
                               {"symbol": "000001", "quantity": 400}]},
            ],
        }
        merged = node._all_positions(portfolio)
        assert [p["symbol"] for p in merged] == ["688598", "600000", "000001"]

    def test_single_account_equivalence(self):
        """单账户现状下与 accounts[0].positions 逐字节等价。"""
        from src.got.nodes.portfolio_decision import PortfolioDecisionNode
        node = PortfolioDecisionNode.__new__(PortfolioDecisionNode)
        positions = [{"symbol": "688598", "quantity": 100}]
        portfolio = {"accounts": [{"positions": positions}]}
        assert node._all_positions(portfolio) == positions

    def test_empty_portfolio(self):
        from src.got.nodes.portfolio_decision import PortfolioDecisionNode
        node = PortfolioDecisionNode.__new__(PortfolioDecisionNode)
        assert node._all_positions({}) == []
        assert node._all_positions({"accounts": []}) == []
