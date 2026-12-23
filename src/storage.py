# -*- coding: utf-8 -*-
"""
===================================
A股自选股智能分析系统 - 存储层
===================================

职责：
1. 管理 SQLite 数据库连接（单例模式）
2. 定义 ORM 数据模型
3. 提供数据存取接口
4. 实现智能更新逻辑（断点续传）
"""

import atexit
from contextlib import contextmanager
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, date, timedelta, timezone
from typing import Optional, List, Dict, Any, TYPE_CHECKING, Tuple, Callable, TypeVar, Union

import pandas as pd
from sqlalchemy import (
    create_engine,
    Column,
    String,
    Float,
    Boolean,
    Date,
    DateTime,
    Integer,
    ForeignKey,
    Index,
    UniqueConstraint,
    Text,
    JSON,
    select,
    and_,
    or_,
    delete,
    desc,
    event,
    func,
    text,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import (
    declarative_base,
    sessionmaker,
    Session,
)
from sqlalchemy.exc import IntegrityError, OperationalError

from src.agent.provider_trace import PROVIDER_TRACE_RETENTION_LIMIT
from src.config import get_config

logger = logging.getLogger(__name__)
T = TypeVar("T")
CURRENT_SCHEMA_VERSION = "2026-08-31-exit-pressure"

# SQLAlchemy ORM 基类
Base = declarative_base()

if TYPE_CHECKING:
    from src.search_service import SearchResponse


def utc_naive_now() -> datetime:
    """Return current UTC time without tzinfo for SQLite DateTime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_utc_naive_datetime(value: datetime) -> datetime:
    """Normalize aware datetimes to UTC-naive; treat naive values as UTC-naive."""
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


# === 数据模型定义 ===

class DatabaseSchemaMigration(Base):
    """Applied database schema version marker."""

    __tablename__ = 'schema_migrations'

    version = Column(String(64), primary_key=True)
    description = Column(String(255), nullable=False)
    applied_at = Column(DateTime, default=datetime.now, nullable=False, index=True)


class StockDaily(Base):
    """
    股票日线数据模型

    存储每日行情数据和计算的技术指标
    支持多股票、多日期的唯一约束
    """
    __tablename__ = 'stock_daily'

    # 主键
    id = Column(Integer, primary_key=True, autoincrement=True)

    # 股票代码（如 600519, 000001）
    code = Column(String(10), nullable=False, index=True)

    # §9 canonical_id 双写：指数感知身份标识（如 sh000300 / sh600519 / AAPL）
    # 指数感知：裸码 000300 → sh000300（指数），而非 sz000300（股票）
    # 当前只写不读，后续 PR 切读路径
    canonical_id = Column(String(32), index=True)

    # 交易日期
    date = Column(Date, nullable=False, index=True)

    # OHLC 数据
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)

    # 成交数据
    volume = Column(Float)  # 成交量（股）
    amount = Column(Float)  # 成交额（元）
    pct_chg = Column(Float)  # 涨跌幅（%）

    # 技术指标
    ma5 = Column(Float)
    ma10 = Column(Float)
    ma20 = Column(Float)
    volume_ratio = Column(Float)  # 量比

    # 数据来源
    data_source = Column(String(50))  # 记录数据来源（如 AkshareFetcher）

    # 更新时间
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    # 唯一约束：同一股票同一日期只能有一条数据
    __table_args__ = (
        UniqueConstraint('code', 'date', name='uix_code_date'),
        Index('ix_code_date', 'code', 'date'),
        Index('ix_canonical_id_date', 'canonical_id', 'date'),
    )

    def __repr__(self):
        return f"<StockDaily(code={self.code}, date={self.date}, close={self.close})>"
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            'code': self.code,
            'date': self.date,
            'open': self.open,
            'high': self.high,
            'low': self.low,
            'close': self.close,
            'volume': self.volume,
            'amount': self.amount,
            'pct_chg': self.pct_chg,
            'ma5': self.ma5,
            'ma10': self.ma10,
            'ma20': self.ma20,
            'volume_ratio': self.volume_ratio,
            'data_source': self.data_source,
        }


def generate_canonical_id(code: str) -> str:
    """§9 生成 canonical_id（指数感知身份标识）。

    消歧规则（与 index_registry.parse_analysis_target 保持一致）：
    - 裸码默认按**股票**解释（stock_daily 存的是股票日线）：
      6xxxxx → sh，0xxxxx/3xxxxx → sz，8xxxxx/4xxxxx → bj
    - 仅当输入为**显式指数身份**（前缀 sh000001 / 后缀 000001.SH / 中文名 / 别名）
      时才查 IndexRegistry 返回指数 canonical_id
    - 无法识别：返回空字符串

    Examples:
        "000001"    → "sz000001"（平安银行，裸码默认股票）
        "600519"    → "sh600519"（贵州茅台）
        "300750"    → "sz300750"（宁德时代）
        "sh000001"  → "sh000001"（显式前缀 → 上证指数）
        "000001.SH" → "sh000001"（显式后缀 → 上证指数）
    """
    if not code or not isinstance(code, str):
        return ""

    code = code.strip()
    if not code:
        return ""

    # 显式指数身份（带前/后缀、中文名、别名）→ 采用 IndexRegistry 的 canonical_id。
    # 裸码（如 "000001"）经 parse_analysis_target 判定为**股票**，不进入本分支，
    # 从而避免把平安银行(000001)误标成上证指数(sh000001)。
    try:
        from src.got.index_registry import parse_analysis_target
        target = parse_analysis_target(code)
        if target.asset_type == "index" and target.canonical_id:
            return target.canonical_id
    except Exception:
        pass  # Registry 不可用时降级到代码模式推断

    # 股票代码模式推断（A 股规则）
    # 6xxxxx → SH（上交所主板）
    # 0xxxxx → SZ（深交所主板）
    # 3xxxxx → SZ（深交所创业板）
    # 8xxxxx/4xxxxx → BJ（北交所）
    code_upper = code.upper()
    if code_upper.startswith("6"):
        return f"sh{code}"
    elif code_upper.startswith("0") or code_upper.startswith("3"):
        return f"sz{code}"
    elif code_upper.startswith("8") or code_upper.startswith("4"):
        return f"bj{code}"
    else:
        return ""  # 无法识别


class NewsIntel(Base):
    """
    新闻情报数据模型

    存储搜索到的新闻情报条目，用于后续分析与查询
    """
    __tablename__ = 'news_intel'

    id = Column(Integer, primary_key=True, autoincrement=True)

    # 关联用户查询操作
    query_id = Column(String(64), index=True)

    # 股票信息
    code = Column(String(10), nullable=False, index=True)
    name = Column(String(50))

    # 搜索上下文
    dimension = Column(String(32), index=True)  # latest_news / risk_check / earnings / market_analysis / industry
    query = Column(String(255))
    provider = Column(String(32), index=True)

    # 新闻内容
    title = Column(String(300), nullable=False)
    snippet = Column(Text)
    url = Column(String(1000), nullable=False)
    source = Column(String(100))
    published_date = Column(DateTime, index=True)

    # 入库时间
    fetched_at = Column(DateTime, default=datetime.now, index=True)
    query_source = Column(String(32), index=True)  # bot/web/cli/system
    requester_platform = Column(String(20))
    requester_user_id = Column(String(64))
    requester_user_name = Column(String(64))
    requester_chat_id = Column(String(64))
    requester_message_id = Column(String(64))
    requester_query = Column(String(255))

    __table_args__ = (
        UniqueConstraint('url', name='uix_news_url'),
        Index('ix_news_code_pub', 'code', 'published_date'),
    )

    def __repr__(self) -> str:
        return f"<NewsIntel(code={self.code}, title={self.title[:20]}...)>"


class FundamentalSnapshot(Base):
    """
    基本面上下文快照（P0 write-only）。

    仅用于写入，主链路不依赖读取该表，便于后续回测/画像扩展。
    """
    __tablename__ = 'fundamental_snapshot'

    id = Column(Integer, primary_key=True, autoincrement=True)
    query_id = Column(String(64), nullable=False, index=True)
    code = Column(String(10), nullable=False, index=True)
    payload = Column(Text, nullable=False)
    source_chain = Column(Text)
    coverage = Column(Text)
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_fundamental_snapshot_query_code', 'query_id', 'code'),
        Index('ix_fundamental_snapshot_created', 'created_at'),
    )

    def __repr__(self) -> str:
        return f"<FundamentalSnapshot(query_id={self.query_id}, code={self.code})>"


class AnalysisHistory(Base):
    """
    分析结果历史记录模型

    保存每次分析结果，支持按 query_id/股票代码检索
    """
    __tablename__ = 'analysis_history'

    id = Column(Integer, primary_key=True, autoincrement=True)

    # 关联查询链路
    query_id = Column(String(64), index=True)

    # 股票信息
    code = Column(String(10), nullable=False, index=True)
    name = Column(String(50))
    report_type = Column(String(16), index=True)

    # 核心结论
    sentiment_score = Column(Integer)
    operation_advice = Column(String(20))
    trend_prediction = Column(String(50))
    analysis_summary = Column(Text)

    # 详细数据
    raw_result = Column(Text)
    news_content = Column(Text)
    context_snapshot = Column(Text)

    # 狙击点位（用于回测）
    ideal_buy = Column(Float)
    secondary_buy = Column(Float)
    stop_loss = Column(Float)
    take_profit = Column(Float)

    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_analysis_code_time', 'code', 'created_at'),
    )

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            'id': self.id,
            'query_id': self.query_id,
            'code': self.code,
            'name': self.name,
            'report_type': self.report_type,
            'sentiment_score': self.sentiment_score,
            'operation_advice': self.operation_advice,
            'trend_prediction': self.trend_prediction,
            'analysis_summary': self.analysis_summary,
            'raw_result': self.raw_result,
            'news_content': self.news_content,
            'context_snapshot': self.context_snapshot,
            'ideal_buy': self.ideal_buy,
            'secondary_buy': self.secondary_buy,
            'stop_loss': self.stop_loss,
            'take_profit': self.take_profit,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class BacktestResult(Base):
    """单条分析记录的回测结果。"""

    __tablename__ = 'backtest_results'

    id = Column(Integer, primary_key=True, autoincrement=True)

    analysis_history_id = Column(
        Integer,
        ForeignKey('analysis_history.id'),
        nullable=False,
        index=True,
    )

    # 冗余字段，便于按股票筛选
    code = Column(String(10), nullable=False, index=True)
    analysis_date = Column(Date, index=True)

    # 回测参数
    eval_window_days = Column(Integer, nullable=False, default=10)
    engine_version = Column(String(16), nullable=False, default='v1')

    # 状态
    eval_status = Column(String(16), nullable=False, default='pending')
    evaluated_at = Column(DateTime, default=datetime.now, index=True)

    # 建议快照（避免未来分析字段变化导致回测不可解释）
    operation_advice = Column(String(20))
    position_recommendation = Column(String(8))  # long/cash

    # 价格与收益
    start_price = Column(Float)
    end_close = Column(Float)
    max_high = Column(Float)
    min_low = Column(Float)
    stock_return_pct = Column(Float)

    # 方向与结果
    direction_expected = Column(String(16))  # up/down/flat/not_down
    direction_correct = Column(Boolean, nullable=True)
    outcome = Column(String(16))  # win/loss/neutral

    # 目标价命中（仅 long 且配置了止盈/止损时有意义）
    stop_loss = Column(Float)
    take_profit = Column(Float)
    hit_stop_loss = Column(Boolean)
    hit_take_profit = Column(Boolean)
    first_hit = Column(String(16))  # take_profit/stop_loss/ambiguous/neither/not_applicable
    first_hit_date = Column(Date)
    first_hit_trading_days = Column(Integer)

    # 模拟执行（long-only）
    simulated_entry_price = Column(Float)
    simulated_exit_price = Column(Float)
    simulated_exit_reason = Column(String(24))  # stop_loss/take_profit/window_end/cash/ambiguous_stop_loss
    simulated_return_pct = Column(Float)

    __table_args__ = (
        UniqueConstraint(
            'analysis_history_id',
            'eval_window_days',
            'engine_version',
            name='uix_backtest_analysis_window_version',
        ),
        Index('ix_backtest_code_date', 'code', 'analysis_date'),
    )


class BacktestSummary(Base):
    """回测汇总指标（按股票或全局）。"""

    __tablename__ = 'backtest_summaries'

    id = Column(Integer, primary_key=True, autoincrement=True)

    scope = Column(String(16), nullable=False, index=True)  # overall/stock
    code = Column(String(16), index=True)

    eval_window_days = Column(Integer, nullable=False, default=10)
    engine_version = Column(String(16), nullable=False, default='v1')
    computed_at = Column(DateTime, default=datetime.now, index=True)

    # 计数
    total_evaluations = Column(Integer, default=0)
    completed_count = Column(Integer, default=0)
    insufficient_count = Column(Integer, default=0)
    long_count = Column(Integer, default=0)
    cash_count = Column(Integer, default=0)

    win_count = Column(Integer, default=0)
    loss_count = Column(Integer, default=0)
    neutral_count = Column(Integer, default=0)

    # 准确率/胜率
    direction_accuracy_pct = Column(Float)
    win_rate_pct = Column(Float)
    neutral_rate_pct = Column(Float)

    # 收益
    avg_stock_return_pct = Column(Float)
    avg_simulated_return_pct = Column(Float)

    # 目标价触发统计（仅 long 且配置止盈/止损时统计）
    stop_loss_trigger_rate = Column(Float)
    take_profit_trigger_rate = Column(Float)
    ambiguous_rate = Column(Float)
    avg_days_to_first_hit = Column(Float)

    # 诊断字段（JSON 字符串）
    advice_breakdown_json = Column(Text)
    diagnostics_json = Column(Text)

    __table_args__ = (
        UniqueConstraint(
            'scope',
            'code',
            'eval_window_days',
            'engine_version',
            name='uix_backtest_summary_scope_code_window_version',
        ),
    )


class PortfolioAccount(Base):
    """Portfolio account metadata."""

    __tablename__ = 'portfolio_accounts'

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_id = Column(String(64), index=True)
    name = Column(String(64), nullable=False)
    broker = Column(String(64))
    market = Column(String(8), nullable=False, default='cn', index=True)  # cn/hk/us
    base_currency = Column(String(8), nullable=False, default='CNY')
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime, default=datetime.now, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        Index('ix_portfolio_account_owner_active', 'owner_id', 'is_active'),
    )


class PortfolioTrade(Base):
    """Executed trade events used as the source of truth for replay."""

    __tablename__ = 'portfolio_trades'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    trade_uid = Column(String(128))
    symbol = Column(String(16), nullable=False, index=True)
    market = Column(String(8), nullable=False, default='cn')
    currency = Column(String(8), nullable=False, default='CNY')
    trade_date = Column(Date, nullable=False, index=True)
    side = Column(String(8), nullable=False)  # buy/sell
    quantity = Column(Float, nullable=False)
    price = Column(Float, nullable=False)
    fee = Column(Float, default=0.0)
    tax = Column(Float, default=0.0)
    note = Column(String(255))
    dedup_hash = Column(String(64), index=True)
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        UniqueConstraint('account_id', 'trade_uid', name='uix_portfolio_trade_uid'),
        UniqueConstraint('account_id', 'dedup_hash', name='uix_portfolio_trade_dedup_hash'),
        Index('ix_portfolio_trade_account_date', 'account_id', 'trade_date'),
    )


class PortfolioCashLedger(Base):
    """Cash in/out events."""

    __tablename__ = 'portfolio_cash_ledger'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    event_date = Column(Date, nullable=False, index=True)
    direction = Column(String(8), nullable=False)  # in/out
    amount = Column(Float, nullable=False)
    currency = Column(String(8), nullable=False, default='CNY')
    note = Column(String(255))
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_portfolio_cash_account_date', 'account_id', 'event_date'),
    )


class PortfolioCorporateAction(Base):
    """Corporate actions that impact cash or share quantity."""

    __tablename__ = 'portfolio_corporate_actions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    symbol = Column(String(16), nullable=False, index=True)
    market = Column(String(8), nullable=False, default='cn')
    currency = Column(String(8), nullable=False, default='CNY')
    effective_date = Column(Date, nullable=False, index=True)
    action_type = Column(String(24), nullable=False)  # cash_dividend/split_adjustment
    cash_dividend_per_share = Column(Float)
    split_ratio = Column(Float)
    note = Column(String(255))
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_portfolio_ca_account_date', 'account_id', 'effective_date'),
    )


class PortfolioPosition(Base):
    """Latest replayed position snapshot for each symbol in one account."""

    __tablename__ = 'portfolio_positions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    cost_method = Column(String(8), nullable=False, default='fifo')
    symbol = Column(String(16), nullable=False, index=True)
    market = Column(String(8), nullable=False, default='cn')
    currency = Column(String(8), nullable=False, default='CNY')
    quantity = Column(Float, nullable=False, default=0.0)
    avg_cost = Column(Float, nullable=False, default=0.0)
    total_cost = Column(Float, nullable=False, default=0.0)
    last_price = Column(Float, nullable=False, default=0.0)
    market_value_base = Column(Float, nullable=False, default=0.0)
    unrealized_pnl_base = Column(Float, nullable=False, default=0.0)
    valuation_currency = Column(String(8), nullable=False, default='CNY')
    name = Column(String(32), nullable=False, default='')  # 股票中文名
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)

    __table_args__ = (
        UniqueConstraint(
            'account_id',
            'symbol',
            'market',
            'currency',
            'cost_method',
            name='uix_portfolio_position_account_symbol_market_currency',
        ),
    )


class PortfolioPositionLot(Base):
    """Lot-level remaining quantities used by FIFO replay."""

    __tablename__ = 'portfolio_position_lots'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    cost_method = Column(String(8), nullable=False, default='fifo')
    symbol = Column(String(16), nullable=False, index=True)
    market = Column(String(8), nullable=False, default='cn')
    currency = Column(String(8), nullable=False, default='CNY')
    open_date = Column(Date, nullable=False, index=True)
    remaining_quantity = Column(Float, nullable=False, default=0.0)
    unit_cost = Column(Float, nullable=False, default=0.0)
    source_trade_id = Column(Integer, ForeignKey('portfolio_trades.id'))
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)

    __table_args__ = (
        Index('ix_portfolio_lot_account_symbol', 'account_id', 'symbol'),
    )


class PortfolioDailySnapshot(Base):
    """Daily account snapshot generated by read-time replay."""

    __tablename__ = 'portfolio_daily_snapshots'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey('portfolio_accounts.id'), nullable=False, index=True)
    snapshot_date = Column(Date, nullable=False, index=True)
    cost_method = Column(String(8), nullable=False, default='fifo')  # fifo/avg
    base_currency = Column(String(8), nullable=False, default='CNY')
    total_cash = Column(Float, nullable=False, default=0.0)
    total_market_value = Column(Float, nullable=False, default=0.0)
    total_equity = Column(Float, nullable=False, default=0.0)
    unrealized_pnl = Column(Float, nullable=False, default=0.0)
    realized_pnl = Column(Float, nullable=False, default=0.0)
    fee_total = Column(Float, nullable=False, default=0.0)
    tax_total = Column(Float, nullable=False, default=0.0)
    fx_stale = Column(Boolean, nullable=False, default=False)
    payload = Column(Text)
    created_at = Column(DateTime, default=datetime.now, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint(
            'account_id',
            'snapshot_date',
            'cost_method',
            name='uix_portfolio_snapshot_account_date_method',
        ),
    )


class PortfolioFxRate(Base):
    """Cached FX rates used for cross-currency portfolio conversion."""

    __tablename__ = 'portfolio_fx_rates'

    id = Column(Integer, primary_key=True, autoincrement=True)
    from_currency = Column(String(8), nullable=False, index=True)
    to_currency = Column(String(8), nullable=False, index=True)
    rate_date = Column(Date, nullable=False, index=True)
    rate = Column(Float, nullable=False)
    source = Column(String(32), nullable=False, default='manual')
    is_stale = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint(
            'from_currency',
            'to_currency',
            'rate_date',
            name='uix_portfolio_fx_pair_date',
        ),
    )


class ConversationMessage(Base):
    """
    Agent 对话历史记录表
    """
    __tablename__ = 'conversation_messages'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(100), index=True, nullable=False)
    role = Column(String(20), nullable=False)  # user, assistant, system
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.now, index=True)


class ConversationSummary(Base):
    """Rolling summary for visible Agent chat history."""

    __tablename__ = 'conversation_summaries'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(100), nullable=False, unique=True, index=True)
    summary = Column(Text, nullable=False)
    covered_message_id = Column(Integer, nullable=False, default=0)
    source_message_count = Column(Integer, nullable=False, default=0)
    estimated_tokens = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.now, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)


class AgentProviderTurn(Base):
    """Provider protocol trace required for thinking/tool-call roundtrip."""

    __tablename__ = 'agent_provider_turns'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(100), nullable=False, index=True)
    run_id = Column(String(64), nullable=False, index=True)
    provider = Column(String(64), nullable=False, index=True)
    model = Column(String(160), nullable=False, index=True)
    anchor_user_message_id = Column(Integer, nullable=False, index=True)
    anchor_assistant_message_id = Column(Integer, nullable=False, index=True)
    messages_json = Column(Text, nullable=False)
    contains_reasoning = Column(Boolean, nullable=False, default=False)
    contains_tool_calls = Column(Boolean, nullable=False, default=False)
    contains_thinking_blocks = Column(Boolean, nullable=False, default=False)
    must_roundtrip = Column(Boolean, nullable=False, default=False, index=True)
    estimated_tokens = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_agent_provider_turn_bucket', 'session_id', 'provider', 'model', 'must_roundtrip'),
    )


class LLMUsage(Base):
    """One row per litellm.completion() call — token-usage audit log."""

    __tablename__ = 'llm_usage'

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 'analysis' | 'agent' | 'market_review'
    call_type = Column(String(32), nullable=False, index=True)
    model = Column(String(128), nullable=False)
    stock_code = Column(String(16), nullable=True)
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    called_at = Column(DateTime, default=datetime.now, index=True)


class AlertRuleRecord(Base):
    """Persisted alert rule managed through the Alert API."""

    __tablename__ = 'alert_rules'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(64), nullable=False)
    target_scope = Column(String(32), nullable=False, default='single_symbol', index=True)
    target = Column(String(64), nullable=False, index=True)
    alert_type = Column(String(32), nullable=False, index=True)
    parameters = Column(Text, nullable=False, default='{}')
    severity = Column(String(16), nullable=False, default='warning', index=True)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    source = Column(String(16), nullable=False, default='api', index=True)
    cooldown_policy = Column(Text)
    notification_policy = Column(Text)
    created_at = Column(DateTime, default=datetime.now, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)

    __table_args__ = (
        Index('ix_alert_rule_type_target', 'alert_type', 'target'),
    )


class AlertTriggerRecord(Base):
    """Alert trigger history row.

    P1 exposes read APIs and table shape; runtime writer integration lands in
    later phases.
    """

    __tablename__ = 'alert_triggers'

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(Integer, index=True)
    target = Column(String(64), nullable=False, index=True)
    observed_value = Column(Float)
    threshold = Column(Float)
    reason = Column(Text)
    data_source = Column(String(64))
    data_timestamp = Column(DateTime, index=True)
    triggered_at = Column(DateTime, default=datetime.now, index=True)
    status = Column(String(16), nullable=False, default='triggered', index=True)
    diagnostics = Column(Text)

    __table_args__ = (
        Index('ix_alert_trigger_rule_time', 'rule_id', 'triggered_at'),
    )


class AlertNotificationRecord(Base):
    """Notification attempt row for alert triggers.

    P1 exposes read APIs and table shape; runtime writer integration lands in
    later phases.
    """

    __tablename__ = 'alert_notifications'

    id = Column(Integer, primary_key=True, autoincrement=True)
    trigger_id = Column(Integer, index=True)
    channel = Column(String(32), nullable=False, index=True)
    attempt = Column(Integer, nullable=False, default=1)
    success = Column(Boolean, nullable=False, default=False, index=True)
    error_code = Column(String(64))
    retryable = Column(Boolean, nullable=False, default=False)
    latency_ms = Column(Integer)
    diagnostics = Column(Text)
    created_at = Column(DateTime, default=datetime.now, index=True)

    __table_args__ = (
        Index('ix_alert_notification_trigger_channel', 'trigger_id', 'channel'),
    )


class AlertCooldownRecord(Base):
    """Persisted alert cooldown state for DB-managed alert rules."""

    __tablename__ = 'alert_cooldowns'

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(Integer, index=True)
    # Reserved for future non-DB/expanded-scope rules; P4 queries by rule_id.
    rule_key = Column(String(255), index=True)
    target = Column(String(64), nullable=False, index=True)
    severity = Column(String(16), nullable=False, default='warning', index=True)
    last_triggered_at = Column(DateTime, index=True)
    cooldown_until = Column(DateTime, index=True)
    reason = Column(Text)
    state = Column(String(16), nullable=False, default='active', index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)

    __table_args__ = (
        UniqueConstraint('rule_id', 'target', 'severity', name='uix_alert_cooldown_rule_target_severity'),
    )


class DecisionSignalRecord(Base):
    """Persisted AI decision signal asset for Issue #1390 P1."""

    __tablename__ = 'decision_signals'

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_code = Column(String(16), nullable=False, index=True)
    stock_name = Column(String(64))
    market = Column(String(8), nullable=False, index=True)
    source_type = Column(String(32), nullable=False, index=True)
    source_agent = Column(String(64))
    source_report_id = Column(Integer, index=True)
    trace_id = Column(String(64), index=True)
    market_phase = Column(String(24), index=True)
    trigger_source = Column(String(64), nullable=False, index=True)
    action = Column(String(16), nullable=False, index=True)
    action_label = Column(String(32))
    confidence = Column(Float)
    score = Column(Integer)
    horizon = Column(String(16), index=True)
    entry_low = Column(Float)
    entry_high = Column(Float)
    stop_loss = Column(Float)
    target_price = Column(Float)
    invalidation = Column(Text)
    watch_conditions = Column(Text)
    reason = Column(Text)
    risk_summary = Column(Text)
    catalyst_summary = Column(Text)
    evidence_json = Column(Text)
    data_quality_summary_json = Column(Text)
    plan_quality = Column(String(16), nullable=False, default='unknown', index=True)
    status = Column(String(16), nullable=False, default='active', index=True)
    expires_at = Column(DateTime, index=True)
    created_at = Column(DateTime, default=utc_naive_now, index=True)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now, index=True)
    metadata_json = Column(Text)

    __table_args__ = (
        Index('ix_decision_signal_stock_status_time', 'stock_code', 'status', 'created_at'),
        Index('ix_decision_signal_market_status_time', 'market', 'status', 'created_at'),
        Index(
            'ix_decision_signal_report_type_market_stock_action_horizon_phase',
            'source_report_id',
            'source_type',
            'market',
            'stock_code',
            'action',
            'horizon',
            'market_phase',
        ),
        Index(
            'ix_decision_signal_trace_type_market_stock_action_horizon_phase',
            'trace_id',
            'source_type',
            'market',
            'stock_code',
            'action',
            'horizon',
            'market_phase',
        ),
    )


class ScreenerResultRecord(Base):
    """选股流水线结果持久化。"""

    __tablename__ = 'screener_results'

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_date = Column(String(10), nullable=False, index=True)       # 选股日期 YYYY-MM-DD
    stock_code = Column(String(16), nullable=False, index=True)
    stock_name = Column(String(64))
    composite_score = Column(Float)                                  # 综合评分 0-100
    sector = Column(String(64))                                      # 所属板块
    sector_strength = Column(Float)                                  # 板块强度分
    forum_heat = Column(Float)                                       # 论坛热度分
    strategy_score = Column(Float)                                   # 策略评分
    ai_reasoning = Column(Text)                                      # AI 推荐理由
    recommendation = Column(String(16))                              # strong_buy / buy / watch
    risk_tags_json = Column(Text)                                    # 风险标签 JSON 数组
    matched_strategies_json = Column(Text)                           # 匹配策略 JSON 数组
    created_at = Column(DateTime, default=utc_naive_now, index=True)

    __table_args__ = (
        UniqueConstraint('run_date', 'stock_code', name='uix_screener_date_stock'),
        Index('ix_screener_date_score', 'run_date', 'composite_score'),
    )


class ForumSentimentCacheRecord(Base):
    """NGA 大时代舆情采集结果缓存。"""

    __tablename__ = 'forum_sentiment_cache'

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(32), nullable=False, index=True)          # 数据源: nga_dashidai
    stock_code = Column(String(16), index=True)                      # 股票代码（空=整体市场情绪）
    result_json = Column(Text, nullable=False)                       # JSON 序列化结果
    heat_score = Column(Float)                                       # 热度评分
    sentiment_score = Column(Float)                                  # 情绪评分
    fetched_at = Column(DateTime, default=utc_naive_now, index=True)
    expires_at = Column(DateTime, index=True)

    __table_args__ = (
        Index('ix_forum_cache_source_code', 'source', 'stock_code', 'expires_at'),
    )


class SectorHistoryRecord(Base):
    """板块历史涨跌数据持久化（每日快照）。"""

    __tablename__ = 'sector_history'

    id = Column(Integer, primary_key=True, autoincrement=True)
    sector_name = Column(String(64), nullable=False, index=True)     # 板块名称
    board_type = Column(String(16), nullable=False)                   # "concept" | "industry"
    trade_date = Column(String(10), nullable=False, index=True)       # 交易日期 YYYY-MM-DD
    change_pct = Column(Float)                                        # 当日涨跌幅 %
    open_pct = Column(Float)                                          # 开盘涨跌幅（相对前收）
    high_pct = Column(Float)                                          # 最高涨跌幅
    low_pct = Column(Float)                                           # 最低涨跌幅
    volume = Column(Float)                                            # 成交量（手）
    amount = Column(Float)                                            # 成交额（元）
    up_count = Column(Integer)                                        # 上涨成分股数
    down_count = Column(Integer)                                      # 下跌成分股数
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('sector_name', 'trade_date', name='uix_sector_date'),
        Index('ix_sector_history_type_date', 'board_type', 'trade_date'),
    )


class StockDdeRecord(Base):
    """DDE 大单净量历史数据（东方财富 Data Decision Engine）。"""

    __tablename__ = 'stock_dde'

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(10), nullable=False, index=True)
    date = Column(Date, nullable=False, index=True)
    dde_big_order = Column(Float)          # DDE大单净量(%)
    dde_big_order_buy = Column(Float)      # DDE大单买入(%)
    dde_big_order_sell = Column(Float)     # DDE大单卖出(%)
    dde_mid_order = Column(Float)          # DDE中单净量(%)
    dde_small_order = Column(Float)        # DDE小单净量(%)
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('code', 'date', name='uix_dde_code_date'),
        Index('ix_dde_date', 'date'),
    )


class Node4EventRecord(Base):
    """Node 4 消息面事件生命周期追踪。

    解决"中热度消息在滚动窗口中丢失"的问题：
    - 追踪事件从 emerging → fermenting → peak → fading → archived 的完整生命周期
    - 支持跨日记忆：同一事件在不同日期重复出现时，累积 mention_count
    - 用于 LLM prompt 注入：提供"正在发酵"的历史事件上下文

    去重策略：event_id = hash(title + source + date)，同一事件多次出现时 UPSERT
    """

    __tablename__ = 'node4_events'

    event_id = Column(String(64), primary_key=True)  # MD5(title + source + date)
    title = Column(Text, nullable=False)
    source = Column(String(50), nullable=False)  # sina/cls/wallstcn/eastmoney/newsnow
    first_seen = Column(Date, nullable=False, index=True)
    last_seen = Column(Date, nullable=False, index=True)
    mention_count = Column(Integer, default=1)
    mention_count_run_based = Column(Integer, default=0)  # A-P0-7: 旧口径（每次运行+1），与 mention_count（按日去重）双写对比
    sources_seen = Column(Text)  # JSON array: ["sina", "cls", "wallstcn"]
    lifecycle_state = Column(String(20), default='emerging')  # emerging/fermenting/peak/fading/archived
    sentiment_trajectory = Column(Text)  # JSON array: [0.3, 0.5, 0.7]（跨日情感变化）
    category = Column(String(30), index=True)  # policy/industry/global/risk
    significance_score = Column(Float)  # 加权热度（0-1）
    related_events = Column(Text)  # JSON array of event_ids（归一化后的关联事件）
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('ix_node4_lifecycle', 'lifecycle_state', 'last_seen'),
        Index('ix_node4_category_date', 'category', 'first_seen'),
    )

    def get_sources_seen(self) -> List[str]:
        """反序列化 sources_seen JSON 字段"""
        if not self.sources_seen:
            return []
        try:
            return json.loads(self.sources_seen)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_sources_seen(self, sources: List[str]):
        """序列化 sources_seen 为 JSON"""
        self.sources_seen = json.dumps(list(set(sources)), ensure_ascii=False)

    def get_sentiment_trajectory(self) -> List[float]:
        """反序列化 sentiment_trajectory JSON 字段"""
        if not self.sentiment_trajectory:
            return []
        try:
            return json.loads(self.sentiment_trajectory)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_sentiment_trajectory(self, trajectory: List[float]):
        """序列化 sentiment_trajectory 为 JSON"""
        self.sentiment_trajectory = json.dumps(trajectory, ensure_ascii=False)

    def get_related_events(self) -> List[str]:
        """反序列化 related_events JSON 字段"""
        if not self.related_events:
            return []
        try:
            return json.loads(self.related_events)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_related_events(self, event_ids: List[str]):
        """序列化 related_events 为 JSON"""
        self.related_events = json.dumps(event_ids, ensure_ascii=False)


class Node2SectorTrendRecord(Base):
    """Node 2 板块强度趋势追踪。

    解决"板块在某个状态停留多久"的问题：
    - 追踪 strength_score 的日度变化（7 天轨迹）
    - 追踪主线持续时间（mainline_days，用于检测 late_stage）
    - 用于 LLM prompt 注入：提供"强度持续上升"的板块上下文

    设计原则（基于用户反馈 + 文献校准状态机 v2，2026-08-17）：
    - ✅ 追踪"精确状态"（state：active_mainline/high_position_cooling/exhausted_mainline/ambush/defensive_rotation/neutral）
      —— 替代 unified_signal 三值回映射（根因 #3：状态记忆断开），支撑规则版马尔可夫转移矩阵
    - ✅ 追踪"状态驻留天数"（dwell_days，同状态累加/跨状态归 1）—— HMM 论文依据：
      状态转移概率对角占优(0.89–0.99)，切换需最小驻留/置信度门槛
    - ✅ 追踪 RRG 的 3 日 EMA 平滑值（rs_ratio_ema/rs_momentum_ema）—— 日频截面过敏感，
      StockCharts 指出日频 RRG 是周频趋势的"短期 hiccup"，EMA 吸收单日噪音
    - 保留 mainline_days（含 cooling/exhausted 期间连续计数，保住"曾是主线 N 天"记忆）
    """

    __tablename__ = 'node2_sector_trends'

    sector_code = Column(String(20), primary_key=True)
    sector_name = Column(String(100), nullable=False)
    tracking_date = Column(Date, primary_key=True)
    unified_signal = Column(String(20))  # bullish/bearish/neutral（对外信号，非状态机主记忆）
    state = Column(String(32))  # [历史只读] v1 状态机快照；v2 起不再写入
    lane_hint = Column(String(20))  # node2.v2 车道（mainline/launch/ambush/cooling/exhausted/defensive/neutral）
    dwell_days = Column(Integer, default=0)  # 当前状态连续驻留天数
    rrg_ratio_ema = Column(Float)  # RS-Ratio 3日EMA（截面百分位平滑）
    rrg_momentum_ema = Column(Float)  # RS-Momentum 3日EMA（斜率归一化平滑）
    lifecycle_phase = Column(String(30))  # launch/acceleration/mature/late_stage/mature_exhausted
    strength_score = Column(Float)  # 5维加权评分（0-1）
    is_mainline = Column(Boolean, default=False, index=True)  # 是否为主线/降温/衰竭期板块
    mainline_days = Column(Integer, default=0)  # 连续主线天数（含衍生期）
    ambush_days = Column(Integer, default=0)  # 连续埋伏天数
    strength_trajectory = Column(Text)  # JSON array: [0.45, 0.48, 0.52]（最近 7 天强度）
    trend_direction = Column(String(20), index=True)  # increasing/stable/decreasing
    exit_pressure_days = Column(Integer, default=0)  # 退出压力计数器（交易日粒度，同日去重）
    # ── 波次计数器（v3.5 S2：以回撤结构判波，支撑生命周期折扣/续航评估）──
    wave_days = Column(Integer, default=0)  # 当前波次持续天数（出框间隙≥2日+回撤≥10分→重置）
    wave_start_date = Column(Date)  # 当前波次起始日期
    wave_peak_strength = Column(Float)  # 当前波次峰值强度（滚动更新）
    # ── 连续行情相位（P2 前置底座，2026-11-05）──
    # lifecycle_phase 列仍存**适配后**的下游 phase；原始 launch/expansion/mature/decline/dormant
    # 只读 lifecycle_continuous_phase，禁止混用。三者非空才视为「已有新相位历史」。
    lifecycle_continuous_phase = Column(String(20))  # dormant/launch/expansion/mature/decline
    lifecycle_anchor_date = Column(Date)  # 行情锚日（趋势启动日）
    lifecycle_phase_age = Column(Integer)  # 锚日含当日=1，按交易日历
    lifecycle_phase_dwell = Column(Integer)  # 当前相位内真实观测数
    lifecycle_healthy_days = Column(Integer, default=0)
    lifecycle_weak_days = Column(Integer, default=0)
    lifecycle_peak_close = Column(Float)
    lifecycle_last_observation_date = Column(Date)
    lifecycle_transition_reason = Column(String(120))
    lifecycle_data_status = Column(String(20))  # ok / unknown
    lifecycle_time_weight = Column(Float)
    accumulation_score = Column(Float)  # 低位吸筹观察分（enabled 只观察不路由）
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        Index('ix_node2_mainline_duration', 'is_mainline', 'mainline_days'),
        Index('ix_node2_trend_date', 'trend_direction', 'tracking_date'),
    )

    def get_strength_trajectory(self) -> List[float]:
        """反序列化 strength_trajectory JSON 字段"""
        if not self.strength_trajectory:
            return []
        try:
            return json.loads(self.strength_trajectory)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_strength_trajectory(self, trajectory: List[float]):
        """序列化 strength_trajectory 为 JSON"""
        self.strength_trajectory = json.dumps(trajectory, ensure_ascii=False)


class ThemeObservationRecord(Base):
    """主题账本 P1：板块-日观测（append-only，单写者 = theme_ledger builder）。

    `state` 仅作观测特征，不参与 episode 分段；`in_*_output` 是当日输出桶成员标志，
    与内部 state 分列——10-29 短剧「内部 ambush 但被 16 条 cap 截掉」必须可还原。
    """

    __tablename__ = 'theme_observation'

    board_code = Column(String(20), primary_key=True)
    trade_date = Column(Date, primary_key=True)
    theme_id = Column(String(40), index=True)
    board_name = Column(String(100), nullable=False)
    strength = Column(Float)
    state = Column(String(32))  # [历史只读] v1 状态机态；v2 起不再写入
    lane_hint = Column(String(20))  # node2.v2 车道提示（描述用）
    in_active_output = Column(Boolean, default=False)
    in_ambush_output = Column(Boolean, default=False)
    in_near_miss_output = Column(Boolean, default=False)
    in_top_output = Column(Boolean, default=False)
    fund_1d = Column(Float)
    fund_3d = Column(Float)
    fund_status = Column(String(16), default='unknown')
    news_event_ids = Column(JSON, default=list)
    catalyst_event_ids = Column(JSON, default=list)
    heat_rank = Column(Integer)
    ma20 = Column(Float)
    close = Column(Float)
    ret_5d = Column(Float)
    trend_broken = Column(Boolean)
    trend_status = Column(String(16), default='unknown')
    source = Column(String(16), default='real')
    bar_complete = Column(Boolean, default=True)
    run_id = Column(String(64))
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        Index('ix_theme_obs_date', 'trade_date'),
        Index('ix_theme_obs_board_date', 'board_code', 'trade_date'),
    )


class ThemeEpisodeRecord(Base):
    """主题账本 P1：观察段（episode）。age 由交易日历派生，不入库。"""

    __tablename__ = 'theme_episode'

    episode_id = Column(String(64), primary_key=True)
    theme_id = Column(String(40), index=True)
    board_code = Column(String(20), index=True, nullable=False)
    board_name = Column(String(100), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date)
    break_date = Column(Date)
    confirm_date = Column(Date)
    peak_strength = Column(Float, default=0.0)
    peak_date = Column(Date)
    status = Column(String(20), default='open', index=True)
    pending_break_days = Column(Integer, default=0)
    last_observation_date = Column(Date)
    observations = Column(Integer, default=0)
    gaps = Column(Integer, default=0)
    break_reason = Column(String(32), default='')
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ThemeSetupRecord(Base):
    """主题账本 P1：setup 复评申请。armed ≠ buy，必须重走全部闸门。"""

    __tablename__ = 'theme_setup'

    setup_id = Column(String(96), primary_key=True)
    theme_id = Column(String(40), index=True)
    board_code = Column(String(20), index=True, nullable=False)
    board_name = Column(String(100), nullable=False)
    episode_id = Column(String(64), index=True, nullable=False)
    fired_date = Column(Date, nullable=False)
    setup_type = Column(String(16), nullable=False)
    age_days = Column(Integer)
    fund_state = Column(String(16), default='unknown')
    variant_fund_state = Column(String(16), default='unknown')
    status = Column(String(20), default='unknown', index=True)
    expiry_date = Column(Date)
    invalid_reason = Column(String(32), default='')
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        Index('ix_theme_setup_status_expiry', 'status', 'expiry_date'),
    )


class SectorFrameRecord(Base):
    """板块持久框记录（仅主线框）。

    .. deprecated:: 2026-08-31
       主线框系统已废除，职责收编到状态机 exit_pressure_days 计数器。
       表保留历史数据作审计，停止读写。
    """

    __tablename__ = 'sector_frames'

    frame_group = Column(String(50), primary_key=True)  # 产业主题名（如 AI产业链 / 黄金）
    frame_type = Column(String(20), nullable=False)  # mainline（历史兼容，仅主线框使用）
    entry_date = Column(Date, nullable=False)  # 入框日期
    last_update = Column(Date, nullable=False)  # 最近更新日期
    member_codes = Column(Text)  # JSON array: ["880645", "880948"] 当前成员板块 code
    group_score = Column(Float)  # 成员最高 strength_score
    has_strong_member = Column(Boolean, default=False)  # 是否含 S/A 级成员
    consecutive_low_days = Column(Integer, default=0)  # 连续低分天数
    consecutive_rise_days = Column(Integer, default=0)  # 连续上涨天数（埋伏晋升用）
    exit_reason = Column(String(30))  # 踢出原因（过期记录保留）
    is_active = Column(Boolean, default=True, index=True)  # 是否仍在框内
    created_at = Column(DateTime, default=utc_naive_now)

    def get_member_codes(self) -> List[str]:
        if not self.member_codes:
            return []
        try:
            return json.loads(self.member_codes)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_member_codes(self, codes: List[str]):
        self.member_codes = json.dumps(codes, ensure_ascii=False)


class CatalystEventRecord(Base):
    """催化剂日历事件持久化。

    存储板块级前瞻催化剂：财报/解禁/宏观/叙事/全球映射。
    去重策略：event_id = MD5(source + event_type + sector + date)，UPSERT 语义。
    """

    __tablename__ = 'catalyst_events'

    event_id = Column(String(64), primary_key=True)
    event_date = Column(Date, nullable=False, index=True)
    event_type = Column(String(20), nullable=False)
    title = Column(Text, nullable=False)
    sector = Column(String(50), nullable=False, index=True)
    impact_level = Column(Integer, default=1)
    direction = Column(String(10), default='positive')
    confidence = Column(Float, default=1.0)
    consensus_expectation = Column(Text, default='')
    source = Column(String(30), nullable=False)
    category_tag = Column(String(10), default='')
    is_global = Column(Boolean, default=False)
    source_news = Column(String(200), nullable=True)  # 来源新闻标题（LLM 叙事回声检测）
    # T5 多板块扇出（JSON 数组，空/NULL = 未对齐，仅 event.sector 生效）
    affected_sectors = Column(Text, nullable=True)
    # A1（批次 A）证据链：证据档与来源链接（默认 reported，老库回读兼容）
    evidence_tier = Column(String(12), default='reported')   # confirmed / reported / rumor
    source_url = Column(String(500), nullable=True)
    # Node 4 v3.0 催化剂契约（日历匹配/量化证据）
    is_scheduled = Column(Boolean, default=False)
    is_quantified = Column(Boolean, default=False)
    schedule_basis = Column(String(32), nullable=True)   # hard_schedule / llm_narrative
    last_matched_cluster_id = Column(String(64), nullable=True)
    matched_evidence_ids = Column(Text, nullable=True)   # JSON 数组字符串
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)
    expires_at = Column(Date, index=True)

    __table_args__ = (
        Index('ix_catalyst_sector_date', 'sector', 'event_date'),
        Index('ix_catalyst_expires', 'expires_at'),
    )


class CatalystIdentityRecord(Base):
    """global_map 事件身份锚定表（2026-10-21）——同一真实事件的多次新闻命中只锚定一次

    根因：event_id = MD5(source|type|sector|date) 把日期编进 ID，新闻每日再命中同一模板
    即生成新 event_id → 新 P6 行（SK 海力士在「先进封装」19 行，08-20~10-19）。
    本表以 global_event 身份为单位锚定首次 catalyst_date，窗口内永不再滚动。
    """
    __tablename__ = 'catalyst_identities'

    identity_key = Column(String(64), primary_key=True)   # MD5('global_identity|' + global_event)
    first_anchor_date = Column(Date, nullable=False)      # 首次锚定新闻日期
    catalyst_date = Column(Date, nullable=False)          # 首次锚定算出的事件日（窗口内不再滚动）
    source_news = Column(String(200), nullable=True)      # 首次锚定新闻标题
    anchor_count = Column(Integer, default=1)             # 累计再命中次数（观测）
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)


class CatalystRefreshTracker(Base):
    """日历刷新节奏追踪（单行记录，UPSERT 语义）。"""

    __tablename__ = 'catalyst_refresh'

    id = Column(Integer, primary_key=True)
    last_full_refresh = Column(Date, nullable=False)
    trading_days_since_refresh = Column(Integer, default=0)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)


class AmbushPositionSnapshotRecord(Base):
    """埋伏持仓催化剂快照（P4）。

    Phase 2 建仓时写入：记录买入时的催化剂元数据（类型/日期/影响等级/共识预期）。
    每日运行退出检测：与催化剂日历/新闻对账，触发 fade/drift/binary 退出逻辑。
    退出后 is_open=False，保留完整复盘记录（买入快照 + 兑现结果）。

    去重策略：symbol + entry_date 唯一（同一股票同一天不会重复建仓）。
    """

    __tablename__ = 'ambush_position_snapshots'

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), nullable=False, index=True)
    sector_name = Column(String(64), nullable=False, index=True)
    # 催化剂元数据（买入时的快照）
    category_tag = Column(String(10), nullable=False)       # drift / fade / binary
    catalyst_event_id = Column(String(64), default='')
    catalyst_event_title = Column(Text, default='')
    catalyst_event_date = Column(Date)
    impact_level = Column(Integer, default=1)               # 1=★ 2=★★ 3=★★★
    consensus_expectation = Column(Text, default='')
    # 建仓信息
    entry_date = Column(Date, nullable=False, index=True)
    entry_price = Column(Float, nullable=False)
    # 退出追踪
    exit_signal = Column(String(30))                        # fade_sell / drift_exhausted / event_cancelled / dde_graduation
    exit_date = Column(Date)
    exit_price = Column(Float)
    is_open = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('symbol', 'entry_date', name='uix_ambush_snapshot_symbol_date'),
        Index('ix_ambush_snapshot_sector', 'sector_name', 'is_open'),
    )


class HoldingThesisRecord(Base):
    """持仓论点快照（Fix 1-3）。

    Phase 2 建仓时写入：记录买入时的板块/家族锚点，用于板块漂移时校验论点是否仍成立。
    漂移观察时懒建：若 _drift_action_with_grace 发现漂移但家族仍强，则创建 drift_watch 记录。
    卖出时 is_open=False，保留完整复盘记录。

    去重策略：symbol + entry_date 唯一（同一股票同一天不会重复建仓）。
    """

    __tablename__ = 'holding_thesis_snapshots'

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), nullable=False, index=True)
    sector_name = Column(String(64), nullable=False, index=True)
    family_name = Column(String(64), nullable=False)  # 买入时的家族名
    # 买入信息
    entry_date = Column(Date, nullable=False, index=True)
    entry_price = Column(Float, nullable=False)
    composite_at_entry = Column(Float, nullable=True)
    source = Column(String(20), nullable=False)  # "got_buy" / "drift_watch"
    # B3 四态状态机（2026-10-15 拍板）：intact / drift_watch / thesis_broken / closed
    # is_open 降级为派生字段（closed ↔ False），保留以兼容既有消费点
    lifecycle_state = Column(String(20), nullable=False, default="intact", server_default="intact")
    # B2-c 埋伏买入补锚（2026-10-15 拍板）：thesis 为唯一入场锚源，埋伏行关联催化剂事件 ID
    catalyst_event_id = Column(String(64), nullable=True)
    # 主驱动板块归因（TDX 板块代码）与次级驱动板块代码（JSON 列表）
    primary_board_code = Column(String(16), nullable=True)
    secondary_driver_codes = Column(Text, nullable=True)
    # 入库建档 Agent（施工包 3.2）：建档摘要 / 归因来源 / 人工覆写 / 最近尝试日 / 漂移
    entry_thesis_summary = Column(Text, nullable=True)
    attribution_source = Column(String(32), nullable=True)
    manual_override = Column(String(16), nullable=True)
    last_onboarding_attempt_date = Column(Date, nullable=True)
    primary_board_drift = Column(String(32), nullable=True)
    drift_watch_since = Column(Date, nullable=True)  # Fix 3: 漂移观察起始日
    drift_family = Column(String(64), nullable=True)  # Fix 3: 观察时的家族名
    is_open = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('symbol', 'entry_date', name='uix_holding_thesis_symbol_date'),
        Index('ix_holding_thesis_family', 'family_name', 'is_open'),
    )


class TradePlanRecord(Base):
    """决策编排层 v0：每日可执行交易计划（C1，2026-10-15）。

    Phase 2 run() 末尾由 DecisionPlanAssembler.assemble 写入：allocation → 计划行。
    次日 run() 开头由 reconcile 回填执行状态（executed/partial/expired/cancelled）。

    去重策略：(plan_date, symbol, action) 唯一——当日同票同动作一条，重跑 UPSERT 覆盖
    （与 HoldingThesisRecord 同日更新分支语义一致，portfolio_decision.py:2937-2952 先例）。
    Base.metadata.create_all 自动建表，无迁移脚本。
    """

    __tablename__ = 'trade_plans'

    id = Column(Integer, primary_key=True, autoincrement=True)
    plan_date = Column(Date, nullable=False, index=True)
    symbol = Column(String(16), nullable=False, index=True)
    name = Column(String(64))
    lane = Column(String(16))                                  # mainline / ambush / holding_reduce / holding_exit
    action = Column(String(16))
    # 计划动作数量/名义金额：买入为买入股数/金额；卖出/减仓为**卖出股数/卖出金额**（正数）
    target_quantity = Column(Float)
    target_value = Column(Float)
    # 卖出/减仓基线持仓（卖出前股数），供 reconcile 按截图差值识别部分减仓；
    # 买入计划与旧行为 NULL（兼容回退既有逻辑）。
    base_quantity = Column(Float, nullable=True)
    target_weight = Column(Float, nullable=True)
    trigger_price = Column(Float, nullable=True)
    valid_until = Column(Date, nullable=True)
    tranches = Column(Text, nullable=True)                     # JSON 序列化
    execution_status = Column(String(20), default='pending', index=True)  # pending / partial / executed / expired / cancelled
    # immediate（holding_exit 立即清仓）/ conditional（其余条件计划）；
    # NULL = 存量旧行，按 lane/action 推断（见 decision_plan._resolve_execution_mode）。
    execution_mode = Column(String(16), nullable=True)
    fill_price = Column(Float, nullable=True)                  # 保留：实际成交价
    executed_at = Column(DateTime, nullable=True)              # 保留：实际成交时间
    source_composite = Column(Float, nullable=True)
    blocked_reason = Column(String(255), default='')
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('plan_date', 'symbol', 'action', name='uix_trade_plans_date_symbol_action'),
        Index('ix_trade_plans_status', 'plan_date', 'execution_status'),
    )


class StockThemeIdentityRecord(Base):
    """个股主题身份（窄 Agent 输出，2026-10-30）。

    一个 symbol 在 as_of 日最多两条身份（如「具身智能/物理AI」与「动力电池」并存），
    由确定性 diff 生成 identity_change；LLM 不得重写整段记忆。
    """

    __tablename__ = 'stock_theme_identity'

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), nullable=False, index=True)
    theme = Column(String(64), nullable=False)
    as_of = Column(Date, nullable=False, index=True)
    layer = Column(String(32), default='other')                # software_model/hardware/supply_chain/other
    confidence = Column(Float, default=0.0)
    price_beta = Column(Float, nullable=True)
    novelty = Column(Boolean, default=False)
    evidence_json = Column(Text, default='[]')
    first_seen = Column(Date, nullable=True)
    last_seen = Column(Date, nullable=True)
    identity_change = Column(String(32), default='unchanged')  # new/changed/unchanged/removed
    agent_run_id = Column(String(80), nullable=True)
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('symbol', 'theme', 'as_of', name='uix_theme_identity_symbol_theme_date'),
        Index('ix_theme_identity_symbol_date', 'symbol', 'as_of'),
    )


class MoveAttributionRecord(Base):
    """持仓/候选当日涨跌归因（sector_beta/theme_alpha/idiosyncratic/unexplained）。"""

    __tablename__ = 'move_attributions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), nullable=False, index=True)
    date = Column(Date, nullable=False, index=True)
    return_pct = Column(Float, nullable=True)
    bucket = Column(String(32), default='unexplained')
    theme = Column(String(64), nullable=True)
    confidence = Column(Float, default=0.0)
    evidence_json = Column(Text, default='[]')
    residual = Column(Float, nullable=True)
    agent_run_id = Column(String(80), nullable=True)
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('symbol', 'date', name='uix_move_attr_symbol_date'),
        Index('ix_move_attr_date_bucket', 'date', 'bucket'),
    )


class NarrativeRealizationRecord(Base):
    """叙事/身份兑现追踪（主题收益 vs 中证1000 基准，窗口结束后才写）。"""

    __tablename__ = 'narrative_realizations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_kind = Column(String(32), nullable=False)           # identity / thesis / catalyst
    source_id = Column(String(64), nullable=False)
    as_of = Column(Date, nullable=False, index=True)
    horizon_days = Column(Integer, nullable=False)             # 1/3/5
    symbol = Column(String(16), nullable=True)
    theme = Column(String(64), nullable=True)
    entry_date = Column(Date, nullable=True)
    evaluation_date = Column(Date, nullable=True)
    theme_return = Column(Float, nullable=True)
    benchmark_return = Column(Float, nullable=True)
    excess_return = Column(Float, nullable=True)
    direction_correct = Column(Boolean, nullable=True)
    agent_run_id = Column(String(80), nullable=True)
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        UniqueConstraint(
            'source_kind', 'source_id', 'as_of', 'horizon_days',
            name='uix_narrative_realization_key',
        ),
        Index('ix_narrative_realization_asof', 'as_of', 'horizon_days'),
    )


class CatalystRealizationRecord(Base):
    """催化剂事件兑现归档（P6）。

    每个催化剂事件兑现后记录：预期 vs 实际、板块事件后收益、漂移方向对错、
    反向发现/否决/蓄水池转化等标记。

    用途：
    1. 所有可配参数的 A 股本地化校准源
    2. 反向查询通道的存废依据（兑现率统计）
    3. 矛盾否决的准确率统计
    4. 事件类型故事寿命的本地重估

    与 AmbushPositionSnapshotRecord 通过 catalyst_event_id 关联。
    """

    __tablename__ = 'catalyst_realizations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 事件标识
    event_id = Column(String(64), nullable=False, index=True, unique=True)
    event_type = Column(String(20), nullable=False)          # earnings/lockup/narrative/global/macro
    source = Column(String(30), nullable=False)              # akshare_earnings / llm_narrative / global_map / global_manual
    source_type = Column(String(20), nullable=False, default='forward')  # forward / reverse_discovery / veto / reservoir
    # 事件信息
    sector = Column(String(64), nullable=False, index=True)
    title = Column(Text, default='')
    event_date = Column(Date, nullable=False)
    category_tag = Column(String(10), default='')            # drift / fade / binary
    impact_level = Column(Integer, default=1)
    # 预期
    consensus_expectation = Column(Text, default='')
    direction = Column(String(10), default='positive')       # positive / negative / binary
    confidence = Column(Float, default=1.0)
    # 兑现结果
    is_realized = Column(Boolean, default=False, index=True)
    realization_date = Column(Date)                          # 事件实际发生/确认日期
    actual_return = Column(Float)                            # 板块事件后收益 (%)
    drift_direction_correct = Column(Boolean)                # 漂移方向是否预判正确
    # 故事寿命追踪
    story_start_date = Column(Date)                          # 事件开始影响日期
    story_peak_date = Column(Date)                           # 事件影响达峰日期
    story_end_date = Column(Date)                            # 事件影响消退日期
    story_lifetime_days = Column(Integer)                    # 故事寿命（日历日）
    # PEAD 多窗口收益追踪（v2.1 Phase 4：催化剂兑现轨迹）
    day_1_return = Column(Float)                             # 板块 T+1 收益 (%)
    day_3_return = Column(Float)                             # 板块 T+3 收益 (%)
    day_5_return = Column(Float)                             # 板块 T+5 收益 (%)
    max_return_window = Column(Integer)                      # 最大收益出现在第几天（1/3/5）
    max_return_pct = Column(Float)                           # 最大收益率 (%)
    pead_direction = Column(String(16))                      # 漂移方向：aligned / counter / neutral
    # 板块名解析状态（A1 三态化：避免不可解析记录无限重复扫描）
    resolution = Column(String(16))                          # None / "resolved" / "unresolvable"
    # 备注
    notes = Column(Text, default='')
    # Q4-D audit: 数据完整性标记（盘中快照 vs 收盘后数据）
    bar_complete = Column(Boolean, default=True)             # True=收盘后数据, False=盘中快照
    # 时间戳
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('ix_realization_type_date', 'event_type', 'event_date'),
        Index('ix_realization_source_type', 'source_type'),
    )


class Node4RawNewsRecord(Base):
    """Node 4 原始新闻持久化（P1-1）。

    解决问题：5 源全是滚动窗口（新浪 21h / CLS 1h / ...），
    中热度消息在窗口内只出现几小时，滚出后永久丢失。

    每次 _fetch_news() 后将全量原始数据写入此表：
    - 精确匹配去重（title_normalized + source）
    - 相似度兜底（同源近 3 日，title similarity >= 0.45）
    - 发酵检测：appearance_count >= 3 AND julianday(last_seen - first_seen) >= 2

    与 Node4EventRecord 的区别：
    - Node4RawNewsRecord: LLM 提取前的原始新闻（细粒度，跨日出现检测）
    - Node4EventRecord: LLM 提取后的事件（粗粒度，生命周期追踪）
    """

    __tablename__ = 'node4_raw_news'

    id = Column(Integer, primary_key=True, autoincrement=True)
    title_normalized = Column(String(200), nullable=False, index=True)  # 清洗后标题（去标点/统一大小写）
    title_original = Column(Text, nullable=False)  # 原始标题
    source = Column(String(50), nullable=False, index=True)  # sina/cls/wallstcn/eastmoney/newsnow
    fetched_date = Column(Date, nullable=False, index=True)  # 采集日期
    first_seen_date = Column(Date, nullable=False)  # 首次出现日期
    last_seen_date = Column(Date, nullable=False)  # 最近出现日期
    appearance_count = Column(Integer, default=1)  # 跨日出现次数
    appearance_count_run_based = Column(Integer, default=0)  # A-P0-7: 旧口径（每次运行+1），与 appearance_count（按日去重）双写对比
    lifecycle_state = Column(String(20), default='active')  # active/fermenting/archived
    # A1（批次 A）出处链：来源链接与发布时间（采集层透传，旧行 NULL→回读容错）
    url = Column(String(500), nullable=True)
    published_at = Column(String(32), nullable=True)
    # P1-1 URL 指纹（归一化去重键；旧行 NULL = 未采集，消费端跳过该判据）
    url_canonical = Column(String(500), nullable=True, index=True)
    # Node 4 v3.0 原始正文与聚类元数据（旧行 NULL = 未采集）
    raw_key = Column(String(32), nullable=True)
    source_type = Column(String(32), nullable=True)
    snippet = Column(Text, nullable=True)
    level = Column(String(8), nullable=True)
    is_important = Column(Boolean, default=False)
    cluster_id = Column(String(64), nullable=True)
    is_digest = Column(Boolean, default=False)
    # P0-1 热榜元数据（NewsNow 平台名次 / THS 热度；旧行 NULL = 未采集）
    platform = Column(String(32), nullable=True)
    platforms = Column(String(200), nullable=True)  # 去重合并后的平台集合（逗号分隔，观测用）
    rank = Column(Integer, nullable=True)
    heat = Column(Float, nullable=True)
    # 当日快照/运行命中次数（小时快照 × 在榜时长 → 盘中热度轨迹；非热榜行同样计数，纯观测列）
    snapshot_count = Column(Integer, default=0)
    # 时间戳
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('ix_raw_news_source_date', 'source', 'fetched_date'),
        Index('ix_raw_news_lifecycle', 'lifecycle_state', 'last_seen_date'),
        Index('idx_raw_news_cluster_pub', 'cluster_id', 'published_at'),
        Index('idx_raw_news_raw_key', 'raw_key'),
    )


class Node4BoardLedgerRecord(Base):
    """Node 4 v2.0 板块台账（item × board 事件行）。

    每条原始新闻/抽取事件在 314 板块白名单接地后，按 (item_id, board_code, event_kind)
    落一行，供跨日「板块是否被反复提及 / 发酵簇」查询与证据回连。

    与 Node4RawNewsRecord 的区别：
    - Node4RawNewsRecord: 按 (title_normalized, source) 去重的原始新闻粒度
    - Node4BoardLedgerRecord: 按 (item_id, board_code, event_kind) 的板块归属粒度

    唯一键保证同日重跑幂等（UPSERT）；first_seen_date/last_seen_date 支撑
    lookback 窗口与 mention_count 聚合。新表由 Base.metadata.create_all 自动创建。
    """

    __tablename__ = 'node4_board_ledger'

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(String(64), nullable=False)  # 原始条目/事件稳定 ID
    event_kind = Column(String(32), nullable=False, default='raw_news')  # raw_news / bucket_event / ...
    board_code = Column(String(16), nullable=True)  # 314 白名单 board_code（未接地=NULL）
    board_name = Column(String(64), nullable=True)  # 板块名（写入时快照，便于人读）
    title = Column(Text, nullable=False)
    summary = Column(Text, nullable=True)
    source = Column(String(50), nullable=True)  # sina/cls/wallstreetcn/eastmoney/newsnow/...
    url = Column(String(500), nullable=True)
    published_at = Column(String(32), nullable=True)
    stock_code = Column(String(16), nullable=True)  # 事件明确指向的个股（可空）
    signal_bucket = Column(String(32), nullable=True)  # macro_policy/supply_shock/earnings_breakthrough/negative_risk
    content_tag = Column(String(32), nullable=True)  # Node4 macro_digest 软标签
    direction = Column(String(16), nullable=True)  # positive/negative/neutral
    trigger_terms = Column(Text, nullable=True)  # 命中词（JSON 数组字符串）
    confidence = Column(Float, nullable=True)
    mention_count = Column(Integer, default=1)  # 同 (board) 跨日累计提及次数
    first_seen_date = Column(Date, nullable=False)  # 首次出现日期
    last_seen_date = Column(Date, nullable=False)  # 最近出现日期
    # Node 4 v3.0 跨日簇/排序/慢变量元数据
    cluster_id = Column(String(64), nullable=True)
    is_macro_only = Column(Boolean, default=False)
    sources_seen = Column(Text, nullable=True)  # JSON 列表字符串
    relevance_tier = Column(String(16), nullable=True)
    magnitude_tier = Column(String(16), nullable=True)
    is_scheduled = Column(Boolean, default=False)
    is_quantified = Column(Boolean, default=False)
    horizon_type = Column(String(16), nullable=True)
    is_trend_innovation = Column(Boolean, default=False)
    physical_chain = Column(Text, nullable=True)
    # 时间戳
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        UniqueConstraint('item_id', 'board_code', 'event_kind', name='uq_board_ledger_item_board_kind'),
        Index('ix_board_ledger_item', 'item_id'),
        Index('ix_board_ledger_board', 'board_code'),
        Index('ix_board_ledger_stock', 'stock_code'),
        Index('ix_board_ledger_bucket', 'signal_bucket'),
        Index('ix_board_ledger_first_seen', 'first_seen_date'),
        Index('ix_board_ledger_last_seen', 'last_seen_date'),
    )


class Node4ClusterRegistryRecord(Base):
    """Node 4 v3.0 跨日簇注册表（30 天活跃簇稳定身份）。

    主键 ``cluster_id`` 跨日稳定；``member_ids`` 存 ``raw_key`` JSON 列表，
    避免把日期/自增 ID 编入簇身份。新表由 ``Base.metadata.create_all`` 创建。
    """

    __tablename__ = 'node4_cluster_registry'

    cluster_id = Column(String(64), primary_key=True)
    first_seen_date = Column(String(10), nullable=True)
    last_seen_date = Column(String(10), nullable=True)
    first_member_title = Column(Text, nullable=True)
    centroid_embedding = Column(Text, nullable=True)  # JSON 浮点数组
    member_ids = Column(Text, nullable=True)  # JSON 列表（raw_key）
    sources_seen = Column(Text, nullable=True)  # JSON 列表（去重源名）
    mention_count_30d = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('idx_cluster_reg_last_seen', 'last_seen_date'),
    )


class Node4SlowBurnStateRecord(Base):
    """Node 4 v3.0 慢变量潜伏池状态（主键复用 ``node4_cluster_registry.cluster_id``）。"""

    __tablename__ = 'node4_slow_burn_state'

    cluster_id = Column(String(64), primary_key=True)
    title = Column(Text, nullable=True)
    board_code = Column(String(16), nullable=True)
    board_codes = Column(Text, nullable=True)  # JSON 列表
    status = Column(String(16), default='warming_up')
    first_seen_date = Column(String(10), nullable=True)
    last_seen_date = Column(String(10), nullable=True)
    mention_count = Column(Integer, default=0)
    sources_seen = Column(Text, nullable=True)  # JSON 列表
    slope_14d = Column(Float, nullable=True)
    observed_trading_days = Column(Integer, default=0)
    backfilled = Column(Boolean, default=False)
    evidence_ids = Column(Text, nullable=True)  # JSON 列表
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('idx_slow_burn_status_last', 'status', 'last_seen_date'),
    )


class IntelligenceSourceRecord(Base):
    """Intelligence 情报源配置（§6 远端整合）。

    与 news_feeds 的区别：
    - news_feeds: 硬编码 5 源推送型，滚动窗口无持久化
    - IntelligenceService: 可配置源（NewsNow/RSS），持久化到 SQLite，支持 scope 查询

    源类型：
    - newsnow: NewsNow 热榜（需 template_id，如 cls-hot / xueqiu-hotstock）
    - rss: RSS 订阅（需 url）
    """

    __tablename__ = 'intelligence_sources'

    source_id = Column(String(64), primary_key=True)  # 如 "newsnow-cls-hot"
    source_type = Column(String(20), nullable=False)  # newsnow / rss
    template_id = Column(String(50))  # NewsNow 模板 ID（如 cls-hot）
    url = Column(Text)  # RSS URL（仅 rss 类型）
    scope_type = Column(String(20))  # symbol / market / sector（可选，限定查询范围）
    scope_value = Column(String(50))  # 具体值（如 "600519.SH" / "cn" / "半导体"）
    market = Column(String(10), default='cn')  # 市场标识
    enabled = Column(Boolean, default=True)
    name = Column(String(100))  # 人类可读名称
    created_at = Column(DateTime, default=utc_naive_now)
    updated_at = Column(DateTime, default=utc_naive_now, onupdate=utc_naive_now)

    __table_args__ = (
        Index('ix_intel_source_type', 'source_type'),
        Index('ix_intel_source_enabled', 'enabled'),
    )


class IntelligenceItemRecord(Base):
    """Intelligence 情报条目（§6 远端整合）。

    持久化采集到的情报，支持：
    - 按 scope 查询（symbol / market / sector）
    - 按时间范围查询
    - retention 管理（自动清理过期条目）

    与 Node4RawNewsRecord 的区别：
    - Node4RawNewsRecord: 原始新闻，用于 LLM 事件提取前的跨日发酵检测
    - IntelligenceItemRecord: 结构化情报，带 scope 标签，用于 GOT 直接消费
    """

    __tablename__ = 'intelligence_items'

    item_id = Column(String(64), primary_key=True)  # MD5(title + source + published_at)
    source_id = Column(String(64), nullable=False, index=True)  # 关联 intelligence_sources.source_id
    title = Column(Text, nullable=False)
    summary = Column(Text)
    url = Column(Text)
    published_at = Column(DateTime, index=True)  # 发布时间
    fetched_at = Column(DateTime, default=utc_naive_now)  # 采集时间
    # scope 标签（支持按 symbol/market/sector 查询）
    scope_type = Column(String(20))  # symbol / market / sector
    scope_value = Column(String(50))
    market = Column(String(10), default='cn')
    # 元数据
    extra_data = Column(Text)  # JSON 扩展字段（如热度分数、评论数等）
    created_at = Column(DateTime, default=utc_naive_now)

    __table_args__ = (
        Index('ix_intel_item_source_date', 'source_id', 'published_at'),
        Index('ix_intel_item_scope', 'scope_type', 'scope_value'),
    )

    def get_extra_data(self) -> Dict:
        """反序列化 extra_data JSON 字段"""
        if not self.extra_data:
            return {}
        try:
            return json.loads(self.extra_data)
        except (json.JSONDecodeError, TypeError):
            return {}

    def set_extra_data(self, data: Dict):
        """序列化 extra_data 为 JSON"""
        self.extra_data = json.dumps(data, ensure_ascii=False) if data else None


class _DatabaseManagerMeta(type):
    """Serialize DatabaseManager construction across __new__ and __init__."""

    def __call__(cls, *args, **kwargs):
        with cls._init_lock:
            return super().__call__(*args, **kwargs)


class DatabaseManager(metaclass=_DatabaseManagerMeta):
    """
    数据库管理器 - 单例模式
    
    职责：
    1. 管理数据库连接池
    2. 提供 Session 上下文管理
    3. 封装数据存取操作
    """
    
    _instance: Optional['DatabaseManager'] = None
    _init_lock = threading.RLock()
    _initialized: bool = False
    
    def __new__(cls, *args, **kwargs):
        """单例模式实现"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, db_url: Optional[str] = None):
        """
        初始化数据库管理器
        
        Args:
            db_url: 数据库连接 URL（可选，默认从配置读取）
        """
        if getattr(self, '_initialized', False):
            return

        created_engine = None

        try:
            config = get_config()
            if db_url is None:
                db_url = config.get_db_url()

            self._db_url = db_url
            self._sqlite_wal_enabled = config.sqlite_wal_enabled
            self._sqlite_busy_timeout_ms = config.sqlite_busy_timeout_ms
            self._sqlite_write_retry_max = config.sqlite_write_retry_max
            self._sqlite_write_retry_base_delay = config.sqlite_write_retry_base_delay

            engine_kwargs = {
                "echo": False,
                "pool_pre_ping": True,
            }
            if str(db_url).startswith("sqlite:") and self._sqlite_busy_timeout_ms > 0:
                engine_kwargs["connect_args"] = {
                    "timeout": self._sqlite_busy_timeout_ms / 1000,
                }

            # 创建数据库引擎
            created_engine = create_engine(
                db_url,
                **engine_kwargs,
            )
            self._engine = created_engine
            self._is_sqlite_engine = self._engine.url.get_backend_name() == 'sqlite'
            self._sqlite_file_db = self._is_sqlite_engine and self._is_file_sqlite_database()
            self._install_sqlite_pragma_handler()

            # 创建 Session 工厂
            self._SessionLocal = sessionmaker(
                bind=self._engine,
                autocommit=False,
                autoflush=False,
            )

            # 创建所有表
            Base.metadata.create_all(self._engine)
            self._migrate_node2_sector_trends()
            self._migrate_catalyst_realizations()
            self._migrate_catalyst_events()
            self._migrate_deactivate_ambush_frames()
            self._migrate_stock_daily_canonical_id()
            self._migrate_node4_run_based_columns()
            self._migrate_node4_v3_columns()
            self._migrate_thesis_lifecycle_state()
            self._migrate_theme_ledger()
            self._migrate_trade_plan_timing_columns()
            self._ensure_schema_migration_record()

            self._initialized = True
            logger.info(f"数据库初始化完成: {db_url}")

            # 注册退出钩子，确保程序退出时关闭数据库连接
            atexit.register(DatabaseManager._cleanup_engine, self._engine)
        except Exception:
            self._initialized = False
            try:
                if created_engine is not None:
                    created_engine.dispose()
            except Exception as cleanup_exc:
                logger.warning("数据库初始化失败后的引擎清理也失败: %s", cleanup_exc)
            self._engine = None
            self._SessionLocal = None
            self.__class__._instance = None
            raise

    def _migrate_node2_sector_trends(self) -> None:
        """幂等轻量迁移：为 node2_sector_trends 补齐状态机新列。

        SQLAlchemy create_all 只建新表、不补旧表列。老库 upgrade 后缺列会导致
        INSERT/SELECT 抛异常，故此处用 PRAGMA 检查缺列 → ALTER TABLE ADD COLUMN。
        幂等：已存在的列跳过；回滚代码后残留新列无害（SELECT 正常）。
        失败不阻塞启动：_load_all_sector_trends 对缺失列有 try/except 默认值兜底。
        """
        if not self._is_sqlite_engine:
            return
        new_columns = {
            "state": "VARCHAR(32)",
            # node2.v2：车道列（state 停写，历史行只读）
            "lane_hint": "VARCHAR(20)",
            "dwell_days": "INTEGER",
            "rrg_ratio_ema": "FLOAT",
            "rrg_momentum_ema": "FLOAT",
            "exit_pressure_days": "INTEGER DEFAULT 0",
            # v3.5 S2: 波次计数器
            "wave_days": "INTEGER DEFAULT 0",
            "wave_start_date": "DATE",
            "wave_peak_strength": "FLOAT",
            # P2 前置底座：连续行情相位（2026-11-05）
            "lifecycle_continuous_phase": "VARCHAR(20)",
            "lifecycle_anchor_date": "DATE",
            "lifecycle_phase_age": "INTEGER",
            "lifecycle_phase_dwell": "INTEGER",
            "lifecycle_healthy_days": "INTEGER DEFAULT 0",
            "lifecycle_weak_days": "INTEGER DEFAULT 0",
            "lifecycle_peak_close": "FLOAT",
            "lifecycle_last_observation_date": "DATE",
            "lifecycle_transition_reason": "VARCHAR(120)",
            "lifecycle_data_status": "VARCHAR(20)",
            "lifecycle_time_weight": "FLOAT",
            "accumulation_score": "FLOAT",
        }
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name='node2_sector_trends'")
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(text("PRAGMA table_info(node2_sector_trends)")).fetchall()
                }
                for col, col_type in new_columns.items():
                    if col not in existing:
                        session.execute(
                            text(f"ALTER TABLE node2_sector_trends ADD COLUMN {col} {col_type}")
                        )
                        logger.info("[storage] 迁移 node2_sector_trends: 新增列 %s", col)
                session.commit()
        except Exception as exc:
            logger.warning("[storage] node2_sector_trends 列迁移失败，降级运行: %s", exc)

    def _migrate_theme_ledger(self) -> None:
        """幂等迁移：为 theme_setup 补 variant_fund_state（P1 账本表，2026-11-05）。

        表由 create_all 新建，首次上线即含该列；此迁移只覆盖「先建表、后加列」的本地库，
        避免 INSERT 因缺列抛 OperationalError 并被上层 fail-open 静默吞掉。
        """
        if not self._is_sqlite_engine:
            return
        try:
            with self._SessionLocal() as session:
                exists = session.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name='theme_setup'")
                ).scalar()
                if not exists:
                    return
                cols = {
                    row[1]
                    for row in session.execute(text("PRAGMA table_info(theme_setup)")).fetchall()
                }
                if "variant_fund_state" not in cols:
                    session.execute(
                        text("ALTER TABLE theme_setup ADD COLUMN variant_fund_state VARCHAR(16)")
                    )
                    session.commit()
                    logger.info("[storage] 迁移 theme_setup: 新增列 variant_fund_state")

                # node2.v2（2026-11-16）：theme_observation 增 lane_hint（state 停写、历史只读）
                obs_exists = session.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name='theme_observation'")
                ).scalar()
                if obs_exists:
                    obs_cols = {
                        row[1]
                        for row in session.execute(text("PRAGMA table_info(theme_observation)")).fetchall()
                    }
                    if "lane_hint" not in obs_cols:
                        session.execute(
                            text("ALTER TABLE theme_observation ADD COLUMN lane_hint VARCHAR(20)")
                        )
                        session.commit()
                        logger.info("[storage] 迁移 theme_observation: 新增列 lane_hint")
        except Exception as exc:
            logger.warning("[storage] theme_setup 列迁移失败，降级运行: %s", exc)

    def _migrate_thesis_lifecycle_state(self) -> None:
        """幂等轻量迁移：为 holding_thesis_snapshots 补齐 B3 四态状态机列并回填存量行。

        SQLAlchemy create_all 只建新表、不补旧表列。老库缺 lifecycle_state /
        catalyst_event_id 会导致 thesis 写入路径 INSERT/UPDATE 抛 OperationalError
        且被上层 try/except 静默吞掉（违反 R3）。
        模式同 _migrate_catalyst_realizations：PRAGMA table_info → ALTER TABLE → 回填。

        回填规则（B3 资料包迁移路径第 3 条）：
        - is_open=False → closed
        - drift_watch_since 非空 → drift_watch
        - 其余 → intact
        """
        if not self._is_sqlite_engine:
            return
        new_columns = {
            "lifecycle_state": "VARCHAR(20) DEFAULT 'intact'",
            "catalyst_event_id": "VARCHAR(64)",
            "primary_board_code": "VARCHAR(16)",
            "secondary_driver_codes": "TEXT",
            # 施工包 3.2 入库建档字段（旧库 NULL 兼容）
            "entry_thesis_summary": "TEXT",
            "attribution_source": "VARCHAR(32)",
            "manual_override": "VARCHAR(16)",
            "last_onboarding_attempt_date": "DATE",
            "primary_board_drift": "VARCHAR(32)",
        }
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name='holding_thesis_snapshots'"
                    )
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(
                        text("PRAGMA table_info(holding_thesis_snapshots)")
                    ).fetchall()
                }
                for col, col_type in new_columns.items():
                    if col not in existing:
                        session.execute(
                            text(
                                f"ALTER TABLE holding_thesis_snapshots "
                                f"ADD COLUMN {col} {col_type}"
                            )
                        )
                        logger.info(
                            "[storage] 迁移 holding_thesis_snapshots: 新增列 %s", col
                        )
                # 存量回填：SQLite 的 ALTER TABLE ADD COLUMN ... DEFAULT 会给存量行
                # 直接回填 DEFAULT 'intact'（非 NULL），无法用 IS NULL 区分旧库行。
                # 改用证据冲突驱动：仅修正「lifecycle_state='intact' 但 is_open/drift_watch_since
                # 证据矛盾」的行；回填后不再冲突 → 天然幂等（重跑零写入）。
                session.execute(
                    text(
                        "UPDATE holding_thesis_snapshots "
                        "SET lifecycle_state = CASE "
                        "WHEN is_open = 0 THEN 'closed' "
                        "ELSE 'drift_watch' END "
                        "WHERE lifecycle_state = 'intact' "
                        "AND (is_open = 0 OR drift_watch_since IS NOT NULL)"
                    )
                )
                session.commit()
        except Exception as exc:
            logger.warning(
                "[storage] holding_thesis_snapshots 列迁移失败，降级运行: %s", exc
            )
            return

        # 主驱动板块回填：仅填 primary_board_code IS NULL 的存量行，
        # 永不覆盖人工/运行时已写入的非空值；解析不到保持 NULL（不猜测）。
        try:
            name_to_code = self._load_local_board_name_map()
            if name_to_code:
                from src.got.node7.primary_board import resolve_board_code_by_name

                with self._SessionLocal() as session:
                    rows = session.execute(
                        text(
                            "SELECT id, sector_name FROM holding_thesis_snapshots "
                            "WHERE primary_board_code IS NULL "
                            "AND sector_name IS NOT NULL"
                        )
                    ).fetchall()
                    updated = 0
                    for row_id, sector_name in rows:
                        code = resolve_board_code_by_name(sector_name, name_to_code)
                        if not code:
                            continue
                        result = session.execute(
                            text(
                                "UPDATE holding_thesis_snapshots "
                                "SET primary_board_code = :code "
                                "WHERE id = :row_id AND primary_board_code IS NULL"
                            ),
                            {"code": code, "row_id": row_id},
                        )
                        updated += result.rowcount or 0
                    session.commit()
                    if updated:
                        logger.info(
                            "[storage] 迁移 holding_thesis_snapshots: 回填主驱动板块 %d 行",
                            updated,
                        )
        except Exception as exc:
            logger.warning(
                "[storage] holding_thesis_snapshots 主驱动板块回填失败，降级运行: %s",
                exc,
            )

    @staticmethod
    def _load_local_board_name_map() -> Dict[str, str]:
        """读取本地 PIT TDX 板块名 -> board_code 映射（无 IO 回退为空 dict）。"""
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        candidates = []
        pit_root = root / "data" / "pit" / "tdx"
        try:
            if pit_root.is_dir():
                dirs = sorted(
                    (p for p in pit_root.iterdir() if p.is_dir()),
                    key=lambda p: p.name,
                    reverse=True,
                )
                for directory in dirs:
                    candidate = directory / "tdx_board_constituents.json"
                    if candidate.is_file():
                        candidates.append(candidate)
                        break
        except OSError:
            pass
        fallback = root / "data" / "_replay" / "tdx_board_constituents.json"
        if fallback.is_file():
            candidates.append(fallback)

        for path in candidates:
            try:
                with path.open("r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, ValueError):
                continue
            boards = payload.get("boards") if isinstance(payload, dict) else None
            if not isinstance(boards, dict):
                continue
            name_to_code: Dict[str, str] = {}
            for code, entry in boards.items():
                if not isinstance(entry, dict):
                    continue
                board_code = str(code).strip()
                if not board_code:
                    continue
                for key in ("name", "cache_name"):
                    name = entry.get(key)
                    if isinstance(name, str) and name.strip():
                        name_to_code.setdefault(name.strip(), board_code)
            if name_to_code:
                return name_to_code
        return {}

    def _migrate_stock_daily_canonical_id(self) -> None:
        """幂等轻量迁移：为 stock_daily 补齐 §9 canonical_id 列 + 索引，并回填存量行。

        SQLAlchemy create_all 只建新表、不补旧表列。老库缺 canonical_id 列会导致
        save_daily_data 的 INSERT/UPDATE 抛 OperationalError，故此处 PRAGMA 检查缺列
        → ALTER TABLE ADD COLUMN → CREATE INDEX IF NOT EXISTS → 回填 NULL 行。
        幂等：已存在的列/索引跳过；回填只更新 canonical_id IS NULL 的行。
        失败不阻塞启动：canonical_id 当前只写不读。
        """
        if not self._is_sqlite_engine:
            return
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name='stock_daily'"
                    )
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(
                        text("PRAGMA table_info(stock_daily)")
                    ).fetchall()
                }
                if "canonical_id" not in existing:
                    session.execute(
                        text("ALTER TABLE stock_daily ADD COLUMN canonical_id VARCHAR(32)")
                    )
                    logger.info("[storage] 迁移 stock_daily: 新增列 canonical_id")
                session.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_canonical_id_date "
                        "ON stock_daily (canonical_id, date)"
                    )
                )
                session.commit()

                # 回填存量行（只处理 canonical_id IS NULL 的 code）
                rows = session.execute(
                    text(
                        "SELECT DISTINCT code FROM stock_daily "
                        "WHERE canonical_id IS NULL"
                    )
                ).fetchall()
                backfilled = 0
                for row in rows:
                    cid = generate_canonical_id(row[0])
                    if cid:
                        session.execute(
                            text(
                                "UPDATE stock_daily SET canonical_id = :cid "
                                "WHERE code = :code AND canonical_id IS NULL"
                            ),
                            {"cid": cid, "code": row[0]},
                        )
                        backfilled += 1
                if backfilled:
                    session.commit()
                    logger.info(
                        "[storage] 回填 stock_daily.canonical_id：%d 个 code", backfilled
                    )
        except Exception as exc:
            logger.warning(
                "[storage] stock_daily.canonical_id 迁移失败，降级运行: %s", exc
            )

    def _migrate_catalyst_realizations(self) -> None:
        """幂等轻量迁移：为 catalyst_realizations 补齐 PEAD 多窗口新列。

        生产库若为旧版（无 day_1_return 等 6 列），create_all 不补列 →
        check_and_record_realization flush 时 OperationalError。
        模式同 _migrate_node2_sector_trends：PRAGMA table_info → ALTER TABLE。
        """
        if not self._is_sqlite_engine:
            return
        new_columns = {
            "day_1_return": "FLOAT",
            "day_3_return": "FLOAT",
            "day_5_return": "FLOAT",
            "max_return_window": "INTEGER",
            "max_return_pct": "FLOAT",
            "pead_direction": "VARCHAR(16)",
            # A1 三态列：存量库必须补列，否则 P6 的 SELECT/INSERT 抛 OperationalError
            # 被上层静默吞掉（违反 R3），清理脚本跑之前 P6 整体瘫痪
            "resolution": "VARCHAR(16)",
            # Q4-A/P6 盘中快照标记（audit_20260922）：同理缺列会使 register_event
            # 的 INSERT 报错并被 _save_events 吞掉，整批 forward 注册静默瘫痪
            "bar_complete": "BOOLEAN DEFAULT 1",
        }
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name='catalyst_realizations'"
                    )
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(
                        text("PRAGMA table_info(catalyst_realizations)")
                    ).fetchall()
                }
                for col, col_type in new_columns.items():
                    if col not in existing:
                        session.execute(
                            text(
                                f"ALTER TABLE catalyst_realizations "
                                f"ADD COLUMN {col} {col_type}"
                            )
                        )
                        logger.info(
                            "[storage] 迁移 catalyst_realizations: 新增列 %s", col
                        )
                session.commit()
        except Exception as exc:
            logger.warning(
                "[storage] catalyst_realizations 列迁移失败，降级运行: %s", exc
            )

    def _migrate_catalyst_events(self) -> None:
        """幂等轻量迁移：为 catalyst_events 补齐 T5 扇出列（affected_sectors）与证据链列（evidence_tier/source_url）。

        模式同 _migrate_catalyst_realizations：PRAGMA table_info → ALTER TABLE。
        """
        if not self._is_sqlite_engine:
            return
        new_columns = {
            "affected_sectors": "TEXT",
            "evidence_tier": "VARCHAR(12)",
            "source_url": "VARCHAR(500)",
            # Node 4 v3.0 催化剂契约列
            "is_scheduled": "BOOLEAN DEFAULT 0",
            "is_quantified": "BOOLEAN DEFAULT 0",
            "schedule_basis": "VARCHAR(32)",
            "last_matched_cluster_id": "VARCHAR(64)",
            "matched_evidence_ids": "TEXT",
        }
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name='catalyst_events'"
                    )
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(
                        text("PRAGMA table_info(catalyst_events)")
                    ).fetchall()
                }
                for col, col_type in new_columns.items():
                    if col not in existing:
                        session.execute(
                            text(
                                f"ALTER TABLE catalyst_events "
                                f"ADD COLUMN {col} {col_type}"
                            )
                        )
                        logger.info(
                            "[storage] 迁移 catalyst_events: 新增列 %s", col
                        )
                session.commit()
        except Exception as exc:
            logger.warning(
                "[storage] catalyst_events 列迁移失败，降级运行: %s", exc
            )

    def _migrate_deactivate_ambush_frames(self) -> None:
        """主线框废除迁移：将 frame_type='ambush' 的死记录标记为 is_active=0。

        框系统已废除（2026-08-31），sector_frames 表停止读写，保留历史审计。
        幂等：仅影响 frame_type='ambush' 且 is_active=1 的记录。
        """
        if not self._is_sqlite_engine:
            return
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name='sector_frames'")
                ).scalar()
                if not table_exists:
                    return
                result = session.execute(
                    text(
                        "UPDATE sector_frames SET is_active = 0 "
                        "WHERE frame_type = 'ambush' AND is_active = 1"
                    )
                )
                session.commit()
                if result.rowcount > 0:
                    logger.info(
                        "[storage] 框废除迁移: 置 is_active=0 %d 条 ambush 记录",
                        result.rowcount,
                    )
        except Exception as exc:
            logger.warning("[storage] 框废除迁移失败，降级运行: %s", exc)

    def _migrate_trade_plan_timing_columns(self) -> None:
        """幂等轻量迁移：为 trade_plans 补齐执行时序列与卖出基线持仓。

        SQLAlchemy create_all 只建新表、不补旧表列。老库缺 execution_mode /
        fill_price / executed_at / base_quantity 会导致对账/装配路径读取新列时
        抛 OperationalError。
        模式同 _migrate_node4_run_based_columns：PRAGMA table_info → ALTER TABLE。
        新增列全部 nullable，不做破坏性修改；已存在的列跳过。
        """
        if not self._is_sqlite_engine:
            return
        new_columns = {
            "execution_mode": "VARCHAR(16)",
            "fill_price": "FLOAT",
            "executed_at": "DATETIME",
            "base_quantity": "FLOAT",
        }
        try:
            with self._SessionLocal() as session:
                table_exists = session.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name='trade_plans'"
                    )
                ).scalar()
                if not table_exists:
                    return
                existing = {
                    row[1]
                    for row in session.execute(
                        text("PRAGMA table_info(trade_plans)")
                    ).fetchall()
                }
                for col, col_type in new_columns.items():
                    if col not in existing:
                        session.execute(
                            text(
                                f"ALTER TABLE trade_plans ADD COLUMN {col} {col_type}"
                            )
                        )
                        logger.info(
                            "[storage] 迁移 trade_plans: 新增列 %s", col
                        )
                session.commit()
        except Exception as exc:
            logger.warning("[storage] trade_plans 时序列迁移失败，降级运行: %s", exc)

    def _migrate_node4_run_based_columns(self) -> None:
        """幂等轻量迁移：为 node4 表补齐 A-P0-7 双写对比列。

        SQLAlchemy create_all 只建新表、不补旧表列。老库缺列会导致 INSERT/SELECT
        抛 OperationalError，而 news_analysis.py 的 except 只记日志不阻塞主流程，
        ⇒ 事件持久化、跨日去重、lifecycle_state 更新静默全废。

        新增列：
        - node4_events.mention_count_run_based (INTEGER DEFAULT 0)
        - node4_raw_news.appearance_count_run_based (INTEGER DEFAULT 0)
        - node4_raw_news.url / published_at (A1 出处链)
        - node4_raw_news.url_canonical (P1-1 URL 指纹去重键)
        - node4_raw_news.platform / platforms / rank / heat / snapshot_count (P0-1 热榜元数据)

        幂等：已存在的列跳过；失败不阻塞启动。
        """
        if not self._is_sqlite_engine:
            return
        migrations = {
            "node4_events": {
                "mention_count_run_based": "INTEGER DEFAULT 0",
            },
            "node4_board_ledger": {
                "content_tag": "VARCHAR(32)",
            },
            "node4_raw_news": {
                "appearance_count_run_based": "INTEGER DEFAULT 0",
                # A1（批次 A）出处链：采集层透传 url / 发布时间（nullable，旧行 NULL 回读容错）
                "url": "VARCHAR(500)",
                "published_at": "VARCHAR(32)",
                # P1-1 URL 指纹（归一化去重键，旧行 NULL 跳过该判据）
                "url_canonical": "VARCHAR(500)",
                # P0-1 热榜元数据（旧行 NULL = 未采集，消费端 None 判断）
                "platform": "VARCHAR(32)",
                "platforms": "VARCHAR(200)",
                "rank": "INTEGER",
                "heat": "FLOAT",
                "snapshot_count": "INTEGER DEFAULT 0",
            },
        }
        try:
            with self._SessionLocal() as session:
                for table_name, new_columns in migrations.items():
                    table_exists = session.execute(
                        text(
                            "SELECT name FROM sqlite_master "
                            "WHERE type='table' AND name=:table_name"
                        ),
                        {"table_name": table_name},
                    ).scalar()
                    if not table_exists:
                        continue
                    existing = {
                        row[1]
                        for row in session.execute(
                            text(f"PRAGMA table_info({table_name})")
                        ).fetchall()
                    }
                    for col, col_type in new_columns.items():
                        if col not in existing:
                            session.execute(
                                text(
                                    f"ALTER TABLE {table_name} ADD COLUMN {col} {col_type}"
                                )
                            )
                            logger.info(
                                "[storage] 迁移 %s: 新增列 %s", table_name, col
                            )
                session.commit()
        except Exception as exc:
            logger.warning("[storage] node4 列迁移失败，降级运行: %s", exc)

    def _migrate_node4_v3_columns(self) -> None:
        """幂等迁移 Node 4 v3.0 存储契约（列/索引/旧 raw_news 回填）。

        - 为既有 ``node4_raw_news`` 补 7 列并建 2 个新索引；
        - 为既有 ``node4_board_ledger`` 补 10 列；
        - 为新建 ``node4_cluster_registry`` / ``node4_slow_burn_state`` 兜底索引；
        - 回填旧 ``node4_raw_news`` 行（``raw_key`` 为空）：统一 UTC-naive
          ``published_at``、确定性 ``source_type`` 与跨机稳定 ``raw_key``。

        不修改 ``node4_events``。批量提交以保证大表迁移可重入。
        """
        if not self._is_sqlite_engine:
            return
        from src.got.node4.normalization import (
            compute_raw_key,
            infer_source_type,
            normalize_published_at,
        )

        migrations = {
            "node4_raw_news": {
                "raw_key": "VARCHAR(32)",
                "source_type": "VARCHAR(32)",
                "snippet": "TEXT",
                "level": "VARCHAR(8)",
                "is_important": "BOOLEAN DEFAULT 0",
                "cluster_id": "VARCHAR(64)",
                "is_digest": "BOOLEAN DEFAULT 0",
            },
            "node4_board_ledger": {
                "cluster_id": "VARCHAR(64)",
                "is_macro_only": "BOOLEAN DEFAULT 0",
                "sources_seen": "TEXT",
                "relevance_tier": "VARCHAR(16)",
                "magnitude_tier": "VARCHAR(16)",
                "is_scheduled": "BOOLEAN DEFAULT 0",
                "is_quantified": "BOOLEAN DEFAULT 0",
                "horizon_type": "VARCHAR(16)",
                "is_trend_innovation": "BOOLEAN DEFAULT 0",
                "physical_chain": "TEXT",
            },
        }
        indexes = [
            ("idx_raw_news_cluster_pub", "node4_raw_news", "cluster_id, published_at"),
            ("idx_raw_news_raw_key", "node4_raw_news", "raw_key"),
            ("idx_cluster_reg_last_seen", "node4_cluster_registry", "last_seen_date"),
            ("idx_slow_burn_status_last", "node4_slow_burn_state", "status, last_seen_date"),
        ]
        batch_size = 500
        try:
            with self._SessionLocal() as session:
                existing_tables: set[str] = set()
                for table_name, new_columns in migrations.items():
                    table_exists = session.execute(
                        text(
                            "SELECT name FROM sqlite_master "
                            "WHERE type='table' AND name=:table_name"
                        ),
                        {"table_name": table_name},
                    ).scalar()
                    if not table_exists:
                        continue
                    existing_tables.add(table_name)
                    existing = {
                        row[1]
                        for row in session.execute(
                            text(f"PRAGMA table_info({table_name})")
                        ).fetchall()
                    }
                    for col, col_type in new_columns.items():
                        if col not in existing:
                            session.execute(
                                text(
                                    f"ALTER TABLE {table_name} "
                                    f"ADD COLUMN {col} {col_type}"
                                )
                            )
                            logger.info(
                                "[storage] 迁移 v3 %s: 新增列 %s", table_name, col
                            )
                for index_name, table_name, columns in indexes:
                    table_exists = session.execute(
                        text(
                            "SELECT name FROM sqlite_master "
                            "WHERE type='table' AND name=:table_name"
                        ),
                        {"table_name": table_name},
                    ).scalar()
                    if not table_exists:
                        continue
                    session.execute(
                        text(
                            f"CREATE INDEX IF NOT EXISTS {index_name} "
                            f"ON {table_name} ({columns})"
                        )
                    )
                session.commit()

                if "node4_raw_news" in existing_tables:
                    last_id = 0
                    while True:
                        rows = session.execute(
                            text(
                                "SELECT id, source, title_original, published_at, "
                                "source_type FROM node4_raw_news "
                                "WHERE id > :last_id "
                                "AND (raw_key IS NULL OR raw_key = '') "
                                "ORDER BY id LIMIT :limit"
                            ),
                            {"last_id": last_id, "limit": batch_size},
                        ).fetchall()
                        if not rows:
                            break
                        for row in rows:
                            row_id = row[0]
                            source = row[1] or ""
                            title = row[2] or ""
                            source_type = infer_source_type(source, row[4])
                            published_at = normalize_published_at(
                                row[3],
                                source=source,
                                source_type=source_type,
                            )
                            raw_key = compute_raw_key(source, published_at, title)
                            session.execute(
                                text(
                                    "UPDATE node4_raw_news SET raw_key = :raw_key, "
                                    "source_type = :source_type, "
                                    "published_at = :published_at WHERE id = :id"
                                ),
                                {
                                    "raw_key": raw_key,
                                    "source_type": source_type,
                                    "published_at": published_at,
                                    "id": row_id,
                                },
                            )
                        session.commit()
                        last_id = rows[-1][0]
                        if len(rows) < batch_size:
                            break
        except Exception as exc:
            logger.warning(
                "[storage] node4 v3 列迁移失败，降级运行: %s", exc
            )

    def _ensure_schema_migration_record(self) -> None:
        session = self._SessionLocal()
        values = {
            "version": CURRENT_SCHEMA_VERSION,
            "description": "Baseline schema created through SQLAlchemy metadata.create_all",
        }
        try:
            if self._is_sqlite_engine:
                statement = sqlite_insert(DatabaseSchemaMigration).values(**values)
                statement = statement.on_conflict_do_nothing(index_elements=["version"])
                session.execute(statement)
            else:
                session.execute(DatabaseSchemaMigration.__table__.insert().values(**values))
            session.commit()
        except IntegrityError:
            session.rollback()
            with self._SessionLocal() as verify_session:
                existing = verify_session.get(DatabaseSchemaMigration, CURRENT_SCHEMA_VERSION)
            if existing is None:
                raise
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @classmethod
    def get_instance(cls) -> 'DatabaseManager':
        """获取单例实例"""
        with cls._init_lock:
            if cls._instance is None:
                cls()
            return cls._instance
    
    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（用于测试）"""
        with cls._init_lock:
            if cls._instance is not None:
                if hasattr(cls._instance, '_engine') and cls._instance._engine is not None:
                    cls._instance._engine.dispose()
                cls._instance._initialized = False
                cls._instance = None

    @classmethod
    def _cleanup_engine(cls, engine) -> None:
        """
        清理数据库引擎（atexit 钩子）

        确保程序退出时关闭所有数据库连接，避免 ResourceWarning

        Args:
            engine: SQLAlchemy 引擎对象
        """
        try:
            if engine is not None:
                engine.dispose()
                logger.debug("数据库引擎已清理")
        except Exception as e:
            logger.warning(f"清理数据库引擎时出错: {e}")

    def _install_sqlite_pragma_handler(self) -> None:
        """为 SQLite 连接安装竞争保护参数。"""
        if not self._is_sqlite_engine:
            return

        @event.listens_for(self._engine, "connect")
        def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute(f"PRAGMA busy_timeout={int(self._sqlite_busy_timeout_ms)}")
                if self._sqlite_file_db and self._sqlite_wal_enabled:
                    cursor.execute("PRAGMA journal_mode=WAL")
            except Exception as exc:
                logger.warning("初始化 SQLite PRAGMA 失败: %s", exc)
            finally:
                cursor.close()

    def _is_file_sqlite_database(self) -> bool:
        database = (self._engine.url.database or "").strip()
        return bool(database) and database.lower() != ":memory:"

    def _run_write_transaction(
        self,
        operation_name: str,
        write_operation: Callable[[Session], T],
    ) -> T:
        max_retries = self._sqlite_write_retry_max if self._is_sqlite_engine else 0

        for attempt in range(max_retries + 1):
            session = self.get_session()
            try:
                if self._is_sqlite_engine:
                    # Acquire the SQLite writer lock before any reads inside
                    # `write_operation()` so pre-write existence checks and the
                    # later upsert share one consistent write window.
                    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                result = write_operation(session)
                session.commit()
                return result
            except OperationalError as exc:
                session.rollback()
                if (
                    self._is_sqlite_engine
                    and self._is_sqlite_locked_error(exc)
                    and attempt < max_retries
                ):
                    delay = self._sqlite_write_retry_base_delay * (2 ** attempt)
                    logger.warning(
                        "SQLite 写入锁冲突，准备重试: %s (%s/%s, %.2fs)",
                        operation_name,
                        attempt + 1,
                        max_retries,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    @staticmethod
    def _is_sqlite_locked_error(exc: OperationalError) -> bool:
        err_text = str(getattr(exc, "orig", exc)).lower()
        return any(
            token in err_text
            for token in (
                "database is locked",
                "database schema is locked",
                "database table is locked",
            )
        )

    @staticmethod
    def _normalize_daily_date(value: Any) -> Any:
        if isinstance(value, str):
            return datetime.strptime(value, '%Y-%m-%d').date()
        if isinstance(value, pd.Timestamp):
            return value.date()
        if isinstance(value, datetime):
            return value.date()
        return value

    @staticmethod
    def _normalize_sql_value(value: Any) -> Any:
        return None if pd.isna(value) else value
    
    def get_session(self) -> Session:
        """
        获取数据库 Session
        
        使用示例:
            with db.get_session() as session:
                # 执行查询
                session.commit()  # 如果需要
        """
        if not getattr(self, '_initialized', False) or not hasattr(self, '_SessionLocal'):
            raise RuntimeError(
                "DatabaseManager 未正确初始化。"
                "请确保通过 DatabaseManager.get_instance() 获取实例。"
            )
        session = self._SessionLocal()
        try:
            return session
        except Exception:
            session.close()
            raise

    @contextmanager
    def session_scope(self):
        """Provide a transactional scope around a series of operations."""
        session = self.get_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    
    def has_today_data(self, code: str, target_date: Optional[date] = None) -> bool:
        """
        检查是否已有指定日期的数据
        
        用于断点续传逻辑：如果已有数据则跳过网络请求
        
        Args:
            code: 股票代码
            target_date: 目标日期（默认今天）
            
        Returns:
            是否存在数据
        """
        if target_date is None:
            target_date = date.today()
        # 注意：这里的 target_date 语义是“自然日”，而不是“最新交易日”。
        # 在周末/节假日/非交易日运行时，即使数据库已有最新交易日数据，这里也会返回 False。
        # 该行为目前保留（按需求不改逻辑）。
        
        with self.get_session() as session:
            result = session.execute(
                select(StockDaily).where(
                    and_(
                        StockDaily.code == code,
                        StockDaily.date == target_date
                    )
                )
            ).scalar_one_or_none()
            
            return result is not None
    
    def get_latest_data(
        self, 
        code: str, 
        days: int = 2
    ) -> List[StockDaily]:
        """
        获取最近 N 天的数据
        
        用于计算"相比昨日"的变化
        
        Args:
            code: 股票代码
            days: 获取天数
            
        Returns:
            StockDaily 对象列表（按日期降序）
        """
        with self.get_session() as session:
            results = session.execute(
                select(StockDaily)
                .where(StockDaily.code == code)
                .order_by(desc(StockDaily.date))
                .limit(days)
            ).scalars().all()
            
            return list(results)

    def save_news_intel(
        self,
        code: str,
        name: str,
        dimension: str,
        query: str,
        response: 'SearchResponse',
        query_context: Optional[Dict[str, str]] = None
    ) -> int:
        """
        保存新闻情报到数据库

        去重策略：
        - 优先按 URL 去重（唯一约束）
        - URL 缺失时按 title + source + published_date 进行软去重

        关联策略：
        - query_context 记录用户查询信息（平台、用户、会话、原始指令等）
        """
        if not response or not response.results:
            return 0

        saved_count = 0
        query_ctx = query_context or {}
        current_query_id = (query_ctx.get("query_id") or "").strip()

        def _write(session: Session) -> int:
            local_saved_count = 0

            for item in response.results:
                title = (item.title or '').strip()
                url = (item.url or '').strip()
                source = (item.source or '').strip()
                snippet = (item.snippet or '').strip()
                published_date = self._parse_published_date(item.published_date)

                if not title and not url:
                    continue

                url_key = url or self._build_fallback_url_key(
                    code=code,
                    title=title,
                    source=source,
                    published_date=published_date
                )

                existing = session.execute(
                    select(NewsIntel).where(NewsIntel.url == url_key)
                ).scalar_one_or_none()

                if existing:
                    existing.name = name or existing.name
                    existing.dimension = dimension or existing.dimension
                    existing.query = query or existing.query
                    existing.provider = response.provider or existing.provider
                    existing.snippet = snippet or existing.snippet
                    existing.source = source or existing.source
                    existing.published_date = published_date or existing.published_date
                    existing.fetched_at = datetime.now()

                    if query_context:
                        if not existing.query_id and current_query_id:
                            existing.query_id = current_query_id
                        existing.query_source = (
                            query_context.get("query_source") or existing.query_source
                        )
                        existing.requester_platform = (
                            query_context.get("requester_platform") or existing.requester_platform
                        )
                        existing.requester_user_id = (
                            query_context.get("requester_user_id") or existing.requester_user_id
                        )
                        existing.requester_user_name = (
                            query_context.get("requester_user_name") or existing.requester_user_name
                        )
                        existing.requester_chat_id = (
                            query_context.get("requester_chat_id") or existing.requester_chat_id
                        )
                        existing.requester_message_id = (
                            query_context.get("requester_message_id") or existing.requester_message_id
                        )
                        existing.requester_query = (
                            query_context.get("requester_query") or existing.requester_query
                        )
                    continue

                try:
                    with session.begin_nested():
                        record = NewsIntel(
                            code=code,
                            name=name,
                            dimension=dimension,
                            query=query,
                            provider=response.provider,
                            title=title,
                            snippet=snippet,
                            url=url_key,
                            source=source,
                            published_date=published_date,
                            fetched_at=datetime.now(),
                            query_id=current_query_id or None,
                            query_source=query_ctx.get("query_source"),
                            requester_platform=query_ctx.get("requester_platform"),
                            requester_user_id=query_ctx.get("requester_user_id"),
                            requester_user_name=query_ctx.get("requester_user_name"),
                            requester_chat_id=query_ctx.get("requester_chat_id"),
                            requester_message_id=query_ctx.get("requester_message_id"),
                            requester_query=query_ctx.get("requester_query"),
                        )
                        session.add(record)
                        session.flush()
                    local_saved_count += 1
                except IntegrityError:
                    logger.debug("新闻情报重复（已跳过）: %s %s", code, url_key)

            return local_saved_count

        try:
            saved_count = self._run_write_transaction(
                f"save_news_intel[{code}]",
                _write,
            )
            logger.info(f"保存新闻情报成功: {code}, 新增 {saved_count} 条")
        except Exception as e:
            logger.error(f"保存新闻情报失败: {e}")
            raise

        return saved_count

    def save_fundamental_snapshot(
        self,
        query_id: str,
        code: str,
        payload: Optional[Dict[str, Any]],
        source_chain: Optional[Any] = None,
        coverage: Optional[Any] = None,
    ) -> int:
        """
        保存基本面快照（P0 write-only）。失败不抛异常，返回写入条数 0/1。
        """
        if not query_id or not code or payload is None:
            return 0

        try:
            def _write(session: Session) -> int:
                session.add(
                    FundamentalSnapshot(
                        query_id=query_id,
                        code=code,
                        payload=self._safe_json_dumps(payload),
                        source_chain=self._safe_json_dumps(source_chain or []),
                        coverage=self._safe_json_dumps(coverage or {}),
                    )
                )
                return 1
            return self._run_write_transaction(
                f"save_fundamental_snapshot[{query_id}:{code}]",
                _write,
            )
        except Exception as e:
            logger.debug(
                "基本面快照写入失败（fail-open）: query_id=%s code=%s err=%s",
                query_id,
                code,
                e,
            )
            return 0

    def get_latest_fundamental_snapshot(
        self,
        query_id: str,
        code: str,
    ) -> Optional[Dict[str, Any]]:
        """
        获取指定 query_id + code 的最新基本面快照 payload。

        读取失败或不存在时返回 None（fail-open）。
        """
        if not query_id or not code:
            return None

        with self.get_session() as session:
            try:
                row = session.execute(
                    select(FundamentalSnapshot)
                    .where(
                        and_(
                            FundamentalSnapshot.query_id == query_id,
                            FundamentalSnapshot.code == code,
                        )
                    )
                    .order_by(desc(FundamentalSnapshot.created_at))
                    .limit(1)
                ).scalar_one_or_none()
            except Exception as e:
                logger.debug(
                    "基本面快照读取失败（fail-open）: query_id=%s code=%s err=%s",
                    query_id,
                    code,
                    e,
                )
                return None

            if row is None:
                return None
            try:
                payload = json.loads(row.payload or "{}")
                return payload if isinstance(payload, dict) else None
            except Exception:
                return None

    def get_recent_news(self, code: str, days: int = 7, limit: int = 20) -> List[NewsIntel]:
        """
        获取指定股票最近 N 天的新闻情报
        """
        cutoff_date = datetime.now() - timedelta(days=days)

        with self.get_session() as session:
            results = session.execute(
                select(NewsIntel)
                .where(
                    and_(
                        NewsIntel.code == code,
                        NewsIntel.fetched_at >= cutoff_date
                    )
                )
                .order_by(desc(NewsIntel.fetched_at))
                .limit(limit)
            ).scalars().all()

            return list(results)

    def get_news_intel_by_query_id(self, query_id: str, limit: int = 20) -> List[NewsIntel]:
        """
        根据 query_id 获取新闻情报列表

        Args:
            query_id: 分析记录唯一标识
            limit: 返回数量限制

        Returns:
            NewsIntel 列表（按发布时间或抓取时间倒序）
        """
        from sqlalchemy import func

        with self.get_session() as session:
            results = session.execute(
                select(NewsIntel)
                .where(NewsIntel.query_id == query_id)
                .order_by(
                    desc(func.coalesce(NewsIntel.published_date, NewsIntel.fetched_at)),
                    desc(NewsIntel.fetched_at)
                )
                .limit(limit)
            ).scalars().all()

            return list(results)

    def save_analysis_history(
        self,
        result: Any,
        query_id: str,
        report_type: str,
        news_content: Optional[str],
        context_snapshot: Optional[Dict[str, Any]] = None,
        save_snapshot: bool = True
    ) -> int:
        """
        保存分析结果历史记录
        """
        if result is None:
            return 0

        sniper_points = self._extract_sniper_points(result)
        raw_result = self._build_raw_result(result)
        context_text = None
        if save_snapshot and context_snapshot is not None:
            context_text = self._safe_json_dumps(context_snapshot)

        try:
            def _write(session: Session) -> int:
                session.add(
                    AnalysisHistory(
                        query_id=query_id,
                        code=result.code,
                        name=result.name,
                        report_type=report_type,
                        sentiment_score=result.sentiment_score,
                        operation_advice=result.operation_advice,
                        trend_prediction=result.trend_prediction,
                        analysis_summary=result.analysis_summary,
                        raw_result=self._safe_json_dumps(raw_result),
                        news_content=news_content,
                        context_snapshot=context_text,
                        ideal_buy=sniper_points.get("ideal_buy"),
                        secondary_buy=sniper_points.get("secondary_buy"),
                        stop_loss=sniper_points.get("stop_loss"),
                        take_profit=sniper_points.get("take_profit"),
                        created_at=datetime.now(),
                    )
                )
                return 1
            return self._run_write_transaction(
                f"save_analysis_history[{result.code}]",
                _write,
            )
        except Exception as e:
            logger.error(f"保存分析历史失败: {e}")
            return 0

    def update_analysis_history_diagnostics(
        self,
        *,
        query_id: str,
        code: Optional[str] = None,
        diagnostics: Optional[Dict[str, Any]] = None,
        notification_runs: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """
        更新已保存分析历史的运行诊断快照。

        通知结果通常在分析历史落库后才产生，因此这里仅补写
        context_snapshot.diagnostics，不改变报告正文或其它历史字段。
        """
        if not query_id or (diagnostics is None and not notification_runs):
            return 0

        try:
            def _write(session: Session) -> int:
                conditions = [AnalysisHistory.query_id == query_id]
                if code:
                    conditions.append(AnalysisHistory.code == code)

                row = session.execute(
                    select(AnalysisHistory)
                    .where(and_(*conditions))
                    .order_by(desc(AnalysisHistory.created_at))
                    .limit(1)
                ).scalars().first()
                if row is None:
                    return 0

                context_snapshot: Dict[str, Any] = {}
                if row.context_snapshot:
                    try:
                        parsed = json.loads(row.context_snapshot)
                        if isinstance(parsed, dict):
                            context_snapshot = parsed
                    except Exception:
                        context_snapshot = {}

                if diagnostics is not None:
                    context_snapshot["diagnostics"] = diagnostics
                else:
                    existing_diagnostics = context_snapshot.get("diagnostics")
                    if not isinstance(existing_diagnostics, dict):
                        existing_diagnostics = {
                            "query_id": query_id,
                            "stock_code": code,
                            "notification_runs": [],
                        }
                    runs = existing_diagnostics.get("notification_runs")
                    if not isinstance(runs, list):
                        runs = []
                    trace_id = existing_diagnostics.get("trace_id")
                    for run in notification_runs or []:
                        if isinstance(run, dict):
                            run_payload = dict(run)
                            if trace_id and not run_payload.get("trace_id"):
                                run_payload["trace_id"] = trace_id
                            runs.append(run_payload)
                    existing_diagnostics["notification_runs"] = runs
                    context_snapshot["diagnostics"] = existing_diagnostics
                row.context_snapshot = self._safe_json_dumps(context_snapshot)
                return 1

            return self._run_write_transaction(
                f"update_analysis_history_diagnostics[{query_id}:{code or '*'}]",
                _write,
            )
        except Exception as e:
            logger.warning(
                "更新分析历史诊断快照失败（fail-open）: query_id=%s code=%s err=%s",
                query_id,
                code,
                e,
            )
            return 0

    def get_analysis_history(
        self,
        code: Optional[str] = None,
        query_id: Optional[str] = None,
        days: int = 30,
        limit: int = 50,
        exclude_query_id: Optional[str] = None,
    ) -> List[AnalysisHistory]:
        """
        Query analysis history records.

        Notes:
        - If query_id is provided, perform exact lookup and ignore days window.
        - If query_id is not provided, apply days-based time filtering.
        - exclude_query_id: exclude records with this query_id (for history comparison).
        """
        cutoff_date = datetime.now() - timedelta(days=days)

        with self.get_session() as session:
            conditions = []

            if query_id:
                conditions.append(AnalysisHistory.query_id == query_id)
            else:
                conditions.append(AnalysisHistory.created_at >= cutoff_date)

            if code:
                conditions.append(AnalysisHistory.code == code)

            # exclude_query_id only applies when not doing exact lookup (query_id is None)
            if exclude_query_id and not query_id:
                conditions.append(AnalysisHistory.query_id != exclude_query_id)

            results = session.execute(
                select(AnalysisHistory)
                .where(and_(*conditions))
                .order_by(desc(AnalysisHistory.created_at))
                .limit(limit)
            ).scalars().all()

            return list(results)
    
    def get_analysis_history_paginated(
        self,
        code: Optional[Union[str, List[str]]] = None,
        report_type: Optional[str] = None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        offset: int = 0,
        limit: int = 20
    ) -> Tuple[List[AnalysisHistory], int]:
        """
        分页查询分析历史记录（带总数）
        
        Args:
            code: 股票代码筛选
            report_type: 报告类型筛选
            start_date: 开始日期（含）
            end_date: 结束日期（含）
            offset: 偏移量（跳过前 N 条）
            limit: 每页数量
            
        Returns:
            Tuple[List[AnalysisHistory], int]: (记录列表, 总数)
        """
        from sqlalchemy import func
        
        with self.get_session() as session:
            conditions = []
            
            if code:
                if isinstance(code, list):
                    codes = [c for c in code if c]
                    if codes:
                        conditions.append(AnalysisHistory.code.in_(codes))
                else:
                    conditions.append(AnalysisHistory.code == code)
            if report_type:
                conditions.append(AnalysisHistory.report_type == report_type)
            if start_date:
                # created_at >= start_date 00:00:00
                conditions.append(AnalysisHistory.created_at >= datetime.combine(start_date, datetime.min.time()))
            if end_date:
                # created_at < end_date+1 00:00:00 (即 <= end_date 23:59:59)
                conditions.append(AnalysisHistory.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
            
            # 构建 where 子句
            where_clause = and_(*conditions) if conditions else True
            
            # 查询总数
            total_query = select(func.count(AnalysisHistory.id)).where(where_clause)
            total = session.execute(total_query).scalar() or 0
            
            # 查询分页数据
            data_query = (
                select(AnalysisHistory)
                .where(where_clause)
                .order_by(desc(AnalysisHistory.created_at))
                .offset(offset)
                .limit(limit)
            )
            results = session.execute(data_query).scalars().all()
            
            return list(results), total
    
    def get_analysis_history_by_id(self, record_id: int) -> Optional[AnalysisHistory]:
        """
        根据数据库主键 ID 查询单条分析历史记录
        
        由于 query_id 可能重复（批量分析时多条记录共享同一 query_id），
        使用主键 ID 确保精确查询唯一记录。
        
        Args:
            record_id: 分析历史记录的主键 ID
            
        Returns:
            AnalysisHistory 对象，不存在返回 None
        """
        with self.get_session() as session:
            result = session.execute(
                select(AnalysisHistory).where(AnalysisHistory.id == record_id)
            ).scalars().first()
            return result

    def delete_analysis_history_records(self, record_ids: List[int]) -> int:
        """
        删除指定的分析历史记录。

        同时清理依赖这些历史记录的回测结果和分析来源决策信号，避免
        依赖历史记录的派生数据残留。DecisionSignal 的 source_report_id
        允许弱引用，因此这里只清理 source_type=analysis 的真实历史绑定信号。

        Args:
            record_ids: 要删除的历史记录主键 ID 列表

        Returns:
            实际删除的历史记录数量
        """
        ids = sorted({int(record_id) for record_id in record_ids if record_id is not None})
        if not ids:
            return 0

        with self.session_scope() as session:
            existing_ids = sorted(
                session.execute(
                    select(AnalysisHistory.id).where(AnalysisHistory.id.in_(ids))
                ).scalars().all()
            )
            if not existing_ids:
                return 0

            session.execute(
                delete(DecisionSignalRecord).where(
                    and_(
                        DecisionSignalRecord.source_type == "analysis",
                        DecisionSignalRecord.source_report_id.in_(existing_ids),
                    )
                )
            )
            session.execute(
                delete(BacktestResult).where(BacktestResult.analysis_history_id.in_(existing_ids))
            )
            result = session.execute(
                delete(AnalysisHistory).where(AnalysisHistory.id.in_(existing_ids))
            )
            return result.rowcount or 0

    def get_distinct_stocks_from_history(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 200,
        include_market_review: bool = False,
    ) -> List[AnalysisHistory]:
        """
        获取历史记录中的不重复股票列表，每只股票取最新一条记录。

        使用子查询按 code 分组取 MAX(id)，再 JOIN 回查完整记录。
        默认排除大盘复盘，避免混入普通个股栏。

        Args:
            start_date: 开始日期
            end_date: 结束日期
            limit: 最大返回数量
            include_market_review: 是否包含大盘复盘记录

        Returns:
            每条股票最新一条 AnalysisHistory 记录列表
        """
        with self.get_session() as session:
            subq = (
                select(
                    AnalysisHistory.code,
                    func.max(AnalysisHistory.id).label("max_id"),
                )
            )
            if start_date:
                subq = subq.where(
                    AnalysisHistory.created_at >= datetime.combine(start_date, datetime.min.time())
                )
            if end_date:
                subq = subq.where(
                    AnalysisHistory.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time())
                )
            if not include_market_review:
                subq = subq.where(
                    and_(
                        AnalysisHistory.code != "MARKET",
                        or_(
                            AnalysisHistory.report_type.is_(None),
                            AnalysisHistory.report_type != "market_review",
                        ),
                    )
                )
            subq = subq.group_by(AnalysisHistory.code).subquery()

            results = (
                session.execute(
                    select(AnalysisHistory)
                    .join(subq, AnalysisHistory.id == subq.c.max_id)
                    .order_by(
                        desc(AnalysisHistory.created_at),
                    )
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return list(results)

    def get_latest_analysis_by_query_id(self, query_id: str) -> Optional[AnalysisHistory]:
        """
        根据 query_id 查询最新一条分析历史记录

        query_id 在批量分析时可能重复，故返回最近创建的一条。

        Args:
            query_id: 分析记录关联的 query_id

        Returns:
            AnalysisHistory 对象，不存在返回 None
        """
        with self.get_session() as session:
            result = session.execute(
                select(AnalysisHistory)
                .where(AnalysisHistory.query_id == query_id)
                .order_by(desc(AnalysisHistory.created_at))
                .limit(1)
            ).scalars().first()
            return result
    
    def get_data_range(
        self, 
        code: str, 
        start_date: date, 
        end_date: date
    ) -> List[StockDaily]:
        """
        获取指定日期范围的数据
        
        Args:
            code: 股票代码
            start_date: 开始日期
            end_date: 结束日期
            
        Returns:
            StockDaily 对象列表
        """
        with self.get_session() as session:
            results = session.execute(
                select(StockDaily)
                .where(
                    and_(
                        StockDaily.code == code,
                        StockDaily.date >= start_date,
                        StockDaily.date <= end_date
                    )
                )
                .order_by(StockDaily.date)
            ).scalars().all()
            
            return list(results)
    
    def save_daily_data(
        self, 
        df: pd.DataFrame, 
        code: str,
        data_source: str = "Unknown"
    ) -> int:
        """
        保存日线数据到数据库
        
        策略：
        - 按 `(code, date)` 做批量 UPSERT，已存在记录会覆盖更新
        - 同一批次内若存在重复日期，以最后一条记录为准
        - SQLite 分支按 chunk 写入以避免绑定参数上限
        
        Args:
            df: 包含日线数据的 DataFrame
            code: 股票代码
            data_source: 数据来源名称
            
        Returns:
            本次实际新增的记录数（不含更新）
        """
        if df is None or df.empty:
            logger.warning(f"保存数据为空，跳过 {code}")
            return 0

        now = datetime.now()
        # §9 canonical_id 双写：生成指数感知身份标识（只写不读）
        canonical_id = generate_canonical_id(code)
        records_by_date: Dict[date, Dict[str, Any]] = {}
        for row in df.to_dict(orient='records'):
            row_date = self._normalize_daily_date(row.get('date'))
            records_by_date[row_date] = {
                'code': code,
                'canonical_id': canonical_id,  # §9 双写
                'date': row_date,
                'open': self._normalize_sql_value(row.get('open')),
                'high': self._normalize_sql_value(row.get('high')),
                'low': self._normalize_sql_value(row.get('low')),
                'close': self._normalize_sql_value(row.get('close')),
                'volume': self._normalize_sql_value(row.get('volume')),
                'amount': self._normalize_sql_value(row.get('amount')),
                'pct_chg': self._normalize_sql_value(row.get('pct_chg')),
                'ma5': self._normalize_sql_value(row.get('ma5')),
                'ma10': self._normalize_sql_value(row.get('ma10')),
                'ma20': self._normalize_sql_value(row.get('ma20')),
                'volume_ratio': self._normalize_sql_value(row.get('volume_ratio')),
                'data_source': data_source,
                'created_at': now,
                'updated_at': now,
            }

        if not records_by_date:
            return 0

        records = list(records_by_date.values())
        batch_dates = list(records_by_date.keys())

        def _write(session: Session) -> int:
            if self._is_sqlite_engine:
                # SQLite has a per-statement bind-parameter limit (commonly 999).
                # Each record has ~15 columns, so chunk upserts to stay within bounds.
                _SQLITE_CHUNK = 50
                # `_run_write_transaction()` opens SQLite writes with
                # `BEGIN IMMEDIATE`, so existence checks and upsert execute
                # within one stable write window.
                existing_dates = set()
                _COUNT_CHUNK = 500
                for j in range(0, len(batch_dates), _COUNT_CHUNK):
                    chunk_dates = batch_dates[j : j + _COUNT_CHUNK]
                    if not chunk_dates:
                        continue
                    existing_dates.update(
                        session.execute(
                            select(StockDaily.date).where(
                                and_(
                                    StockDaily.code == code,
                                    StockDaily.date.in_(chunk_dates),
                                )
                            )
                        ).scalars().all()
                    )
                new_records = [
                    record for record in records if record['date'] not in existing_dates
                ]
                for i in range(0, len(records), _SQLITE_CHUNK):
                    chunk = records[i : i + _SQLITE_CHUNK]
                    stmt = sqlite_insert(StockDaily).values(chunk)
                    excluded = stmt.excluded
                    session.execute(
                        stmt.on_conflict_do_update(
                            index_elements=['code', 'date'],
                            set_={
                                'canonical_id': excluded.canonical_id,  # §9 双写更新
                                'open': excluded.open,
                                'high': excluded.high,
                                'low': excluded.low,
                                'close': excluded.close,
                                'volume': excluded.volume,
                                'amount': excluded.amount,
                                'pct_chg': excluded.pct_chg,
                                'ma5': excluded.ma5,
                                'ma10': excluded.ma10,
                                'ma20': excluded.ma20,
                                'volume_ratio': excluded.volume_ratio,
                                'data_source': excluded.data_source,
                                'updated_at': excluded.updated_at,
                            },
                        )
                    )
                return len(new_records)
            else:
                existing_rows = {
                    row.date: row
                    for row in session.execute(
                        select(StockDaily).where(
                            and_(
                                StockDaily.code == code,
                                StockDaily.date.in_(batch_dates),
                            )
                        )
                    ).scalars().all()
                }
                new_count = 0
                for record in records:
                    existing = existing_rows.get(record['date'])
                    if existing is None:
                        session.add(StockDaily(**record))
                        new_count += 1
                        continue
                    existing.canonical_id = record.get('canonical_id')  # §9 双写更新
                    existing.open = record['open']
                    existing.high = record['high']
                    existing.low = record['low']
                    existing.close = record['close']
                    existing.volume = record['volume']
                    existing.amount = record['amount']
                    existing.pct_chg = record['pct_chg']
                    existing.ma5 = record['ma5']
                    existing.ma10 = record['ma10']
                    existing.ma20 = record['ma20']
                    existing.volume_ratio = record['volume_ratio']
                    existing.data_source = record['data_source']
                    existing.updated_at = record['updated_at']
                return new_count

        try:
            saved_count = self._run_write_transaction(
                f"save_daily_data[{code}]",
                _write,
            )
            logger.info(f"保存 {code} 数据成功，新增 {saved_count} 条")
            return saved_count
        except Exception as e:
            logger.error(f"保存 {code} 数据失败: {e}")
            raise
    
    def get_analysis_context(
        self, 
        code: str,
        target_date: Optional[date] = None
    ) -> Optional[Dict[str, Any]]:
        """
        获取分析所需的上下文数据
        
        返回今日数据 + 昨日数据的对比信息
        
        Args:
            code: 股票代码
            target_date: 目标日期（默认今天）
            
        Returns:
            包含今日数据、昨日对比等信息的字典
        """
        if target_date is None:
            target_date = date.today()
        # 注意：尽管入参提供了 target_date，但当前实现实际使用的是“最新两天数据”（get_latest_data），
        # 并不会按 target_date 精确取当日/前一交易日的上下文。
        # 因此若未来需要支持“按历史某天复盘/重算”的可解释性，这里需要调整。
        # 该行为目前保留（按需求不改逻辑）。
        
        # 获取最近2天数据
        recent_data = self.get_latest_data(code, days=2)
        
        if not recent_data:
            logger.warning(f"未找到 {code} 的数据")
            return None
        
        today_data = recent_data[0]
        yesterday_data = recent_data[1] if len(recent_data) > 1 else None
        
        context = {
            'code': code,
            'date': today_data.date.isoformat(),
            'today': today_data.to_dict(),
        }
        
        if yesterday_data:
            context['yesterday'] = yesterday_data.to_dict()
            
            # 计算相比昨日的变化
            if yesterday_data.volume and yesterday_data.volume > 0:
                context['volume_change_ratio'] = round(
                    today_data.volume / yesterday_data.volume, 2
                )
            
            if yesterday_data.close and yesterday_data.close > 0:
                context['price_change_ratio'] = round(
                    (today_data.close - yesterday_data.close) / yesterday_data.close * 100, 2
                )
            
            # 均线形态判断
            context['ma_status'] = self._analyze_ma_status(today_data)
        
        return context
    
    def _analyze_ma_status(self, data: StockDaily) -> str:
        """
        分析均线形态
        
        判断条件：
        - 多头排列：close > ma5 > ma10 > ma20
        - 空头排列：close < ma5 < ma10 < ma20
        - 震荡整理：其他情况
        """
        # 注意：这里的均线形态判断基于“close/ma5/ma10/ma20”静态比较，
        # 未考虑均线拐点、斜率、或不同数据源复权口径差异。
        # 该行为目前保留（按需求不改逻辑）。
        close = data.close or 0
        ma5 = data.ma5 or 0
        ma10 = data.ma10 or 0
        ma20 = data.ma20 or 0
        
        if close > ma5 > ma10 > ma20 > 0:
            return "多头排列 📈"
        elif close < ma5 < ma10 < ma20 and ma20 > 0:
            return "空头排列 📉"
        elif close > ma5 and ma5 > ma10:
            return "短期向好 🔼"
        elif close < ma5 and ma5 < ma10:
            return "短期走弱 🔽"
        else:
            return "震荡整理 ↔️"

    @staticmethod
    def _parse_published_date(value: Optional[str]) -> Optional[datetime]:
        """
        解析发布时间字符串（失败返回 None）
        """
        if not value:
            return None

        if isinstance(value, datetime):
            return value

        text = str(value).strip()
        if not text:
            return None

        # 优先尝试 ISO 格式
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass

        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y/%m/%d",
        ):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue

        return None

    @staticmethod
    def _safe_json_dumps(data: Any) -> str:
        """
        安全序列化为 JSON 字符串
        """
        try:
            return json.dumps(data, ensure_ascii=False, default=str)
        except Exception:
            return json.dumps(str(data), ensure_ascii=False)

    @staticmethod
    def _build_raw_result(result: Any) -> Dict[str, Any]:
        """
        生成完整分析结果字典
        """
        data = result.to_dict() if hasattr(result, "to_dict") else {}
        data.update({
            'data_sources': getattr(result, 'data_sources', ''),
            'raw_response': getattr(result, 'raw_response', None),
        })
        return data

    @staticmethod
    def _parse_sniper_value(value: Any) -> Optional[float]:
        """
        Parse a sniper point value from various formats to float.

        Handles: numeric types, plain number strings, Chinese price formats
        like "18.50元", range formats like "18.50-19.00", and text with
        embedded numbers while filtering out MA indicators.
        """
        if value is None:
            return None
        if isinstance(value, (int, float)):
            v = float(value)
            return v if v > 0 else None

        text = str(value).replace(',', '').replace('，', '').strip()
        if not text or text == '-' or text == '—' or text == 'N/A':
            return None

        # 尝试直接解析纯数字字符串
        try:
            return float(text)
        except ValueError:
            pass

        # 优先截取 "：" 到 "元" 之间的价格，避免误提取 MA5/MA10 等技术指标数字
        colon_pos = max(text.rfind("："), text.rfind(":"))
        yuan_pos = text.find("元", colon_pos + 1 if colon_pos != -1 else 0)
        if yuan_pos != -1:
            segment_start = colon_pos + 1 if colon_pos != -1 else 0
            segment = text[segment_start:yuan_pos]
            
            # 使用 finditer 并过滤掉 MA 开头的数字
            matches = list(re.finditer(r"-?\d+(?:\.\d+)?", segment))
            valid_numbers = []
            for m in matches:
                # 检查前面是否是 "MA" (忽略大小写)
                start_idx = m.start()
                if start_idx >= 2:
                    prefix = segment[start_idx-2:start_idx].upper()
                    if prefix == "MA":
                        continue
                valid_numbers.append(m.group())
            
            if valid_numbers:
                try:
                    return abs(float(valid_numbers[-1]))
                except ValueError:
                    pass

        # 兜底：无"元"字时，先截去第一个括号后的内容，避免误提取括号内技术指标数字
        # 例如 "1.52-1.53 (回踩MA5/10附近)" → 仅在 "1.52-1.53 " 中搜索
        paren_pos = len(text)
        for paren_char in ('(', '（'):
            pos = text.find(paren_char)
            if pos != -1:
                paren_pos = min(paren_pos, pos)
        search_text = text[:paren_pos].strip() or text  # 括号前为空时降级用全文

        valid_numbers = []
        for m in re.finditer(r"\d+(?:\.\d+)?", search_text):
            start_idx = m.start()
            if start_idx >= 2 and search_text[start_idx-2:start_idx].upper() == "MA":
                continue
            valid_numbers.append(m.group())
        if valid_numbers:
            try:
                return float(valid_numbers[-1])
            except ValueError:
                pass
        return None

    def _extract_sniper_points(self, result: Any) -> Dict[str, Optional[float]]:
        """
        Extract sniper point values from an AnalysisResult.

        Tries multiple extraction paths to handle different dashboard structures:
        1. result.get_sniper_points() (standard path)
        2. Direct dashboard dict traversal with various nesting levels
        3. Fallback from raw_result dict if available
        """
        raw_points = {}

        # Path 1: standard method
        if hasattr(result, "get_sniper_points"):
            raw_points = result.get_sniper_points() or {}

        # Path 2: direct dashboard traversal when standard path yields empty values
        if not any(raw_points.get(k) for k in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")):
            dashboard = getattr(result, "dashboard", None)
            if isinstance(dashboard, dict):
                raw_points = self._find_sniper_in_dashboard(dashboard) or raw_points

        # Path 3: try raw_result for agent mode results
        if not any(raw_points.get(k) for k in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")):
            raw_response = getattr(result, "raw_response", None)
            if isinstance(raw_response, dict):
                raw_points = self._find_sniper_in_dashboard(raw_response) or raw_points

        return {
            "ideal_buy": self._parse_sniper_value(raw_points.get("ideal_buy")),
            "secondary_buy": self._parse_sniper_value(raw_points.get("secondary_buy")),
            "stop_loss": self._parse_sniper_value(raw_points.get("stop_loss")),
            "take_profit": self._parse_sniper_value(raw_points.get("take_profit")),
        }

    @staticmethod
    def _find_sniper_in_dashboard(d: dict) -> Optional[Dict[str, Any]]:
        """
        Recursively search for sniper_points in a dashboard dict.
        Handles various nesting: dashboard.battle_plan.sniper_points,
        dashboard.dashboard.battle_plan.sniper_points, etc.
        """
        if not isinstance(d, dict):
            return None

        # Direct: d has sniper_points keys at top level
        if "ideal_buy" in d:
            return d

        # d.sniper_points
        sp = d.get("sniper_points")
        if isinstance(sp, dict) and sp:
            return sp

        # d.battle_plan.sniper_points
        bp = d.get("battle_plan")
        if isinstance(bp, dict):
            sp = bp.get("sniper_points")
            if isinstance(sp, dict) and sp:
                return sp

        # d.dashboard.battle_plan.sniper_points (double-nested)
        inner = d.get("dashboard")
        if isinstance(inner, dict):
            bp = inner.get("battle_plan")
            if isinstance(bp, dict):
                sp = bp.get("sniper_points")
                if isinstance(sp, dict) and sp:
                    return sp

        return None

    @staticmethod
    def _build_fallback_url_key(
        code: str,
        title: str,
        source: str,
        published_date: Optional[datetime]
    ) -> str:
        """
        生成无 URL 时的去重键（确保稳定且较短）
        """
        date_str = published_date.isoformat() if published_date else ""
        raw_key = f"{code}|{title}|{source}|{date_str}"
        digest = hashlib.md5(raw_key.encode("utf-8")).hexdigest()
        return f"no-url:{code}:{digest}"

    def save_conversation_message(self, session_id: str, role: str, content: str) -> int:
        """
        保存 Agent 对话消息
        """
        with self.session_scope() as session:
            msg = ConversationMessage(
                session_id=session_id,
                role=role,
                content=content
            )
            session.add(msg)
            session.flush()
            return int(msg.id)

    def get_conversation_history(self, session_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """
        获取 Agent 对话历史
        """
        with self.session_scope() as session:
            stmt = select(ConversationMessage).filter(
                ConversationMessage.session_id == session_id
            ).order_by(ConversationMessage.created_at.desc()).limit(limit)
            messages = session.execute(stmt).scalars().all()

            # 倒序返回，保证时间顺序
            return [{"role": msg.role, "content": msg.content} for msg in reversed(messages)]

    def get_visible_conversation_messages(self, session_id: str, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Return visible user/assistant conversation messages in chronological order."""
        with self.session_scope() as session:
            stmt = (
                select(ConversationMessage)
                .where(
                    and_(
                        ConversationMessage.session_id == session_id,
                        ConversationMessage.role.in_(["user", "assistant"]),
                    )
                )
                .order_by(ConversationMessage.created_at, ConversationMessage.id)
            )
            if limit is not None:
                stmt = (
                    stmt.order_by(None)
                    .order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc())
                    .limit(limit)
                )
            messages = session.execute(stmt).scalars().all()
            if limit is not None:
                messages = list(reversed(messages))
            return [
                {
                    "id": msg.id,
                    "role": msg.role,
                    "content": msg.content,
                    "created_at": msg.created_at,
                }
                for msg in messages
                if msg.content
            ]

    def get_conversation_summary(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Return the rolling summary for a conversation session, if present."""
        with self.session_scope() as session:
            stmt = select(ConversationSummary).where(
                ConversationSummary.session_id == session_id
            )
            row = session.execute(stmt).scalar_one_or_none()
            if row is None:
                return None
            return {
                "id": row.id,
                "session_id": row.session_id,
                "summary": row.summary,
                "covered_message_id": row.covered_message_id,
                "source_message_count": row.source_message_count,
                "estimated_tokens": row.estimated_tokens,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }

    def save_agent_provider_turn(
        self,
        *,
        session_id: str,
        run_id: str,
        provider: str,
        model: str,
        anchor_user_message_id: int,
        anchor_assistant_message_id: int,
        messages: List[Dict[str, Any]],
        contains_reasoning: bool,
        contains_tool_calls: bool,
        contains_thinking_blocks: bool,
        must_roundtrip: bool,
        estimated_tokens: int,
    ) -> int:
        """Persist one provider protocol trace and enforce per-model retention."""
        with self.session_scope() as session:
            row = AgentProviderTurn(
                session_id=session_id,
                run_id=run_id,
                provider=provider,
                model=model,
                anchor_user_message_id=int(anchor_user_message_id or 0),
                anchor_assistant_message_id=int(anchor_assistant_message_id or 0),
                messages_json=json.dumps(messages or [], ensure_ascii=False, default=str),
                contains_reasoning=bool(contains_reasoning),
                contains_tool_calls=bool(contains_tool_calls),
                contains_thinking_blocks=bool(contains_thinking_blocks),
                must_roundtrip=bool(must_roundtrip),
                estimated_tokens=int(estimated_tokens or 0),
            )
            session.add(row)
            session.flush()
            row_id = int(row.id)
            if row.must_roundtrip:
                self._trim_agent_provider_turns(
                    session=session,
                    session_id=session_id,
                    provider=provider,
                    model=model,
                    keep=PROVIDER_TRACE_RETENTION_LIMIT,
                )
            return row_id

    def get_agent_provider_turns(
        self,
        session_id: str,
        *,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        must_roundtrip_only: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return provider trace turns in chronological order."""
        with self.session_scope() as session:
            conditions = [AgentProviderTurn.session_id == session_id]
            if provider:
                conditions.append(AgentProviderTurn.provider == provider)
            if model:
                conditions.append(AgentProviderTurn.model == model)
            if must_roundtrip_only:
                conditions.append(AgentProviderTurn.must_roundtrip.is_(True))
            stmt = (
                select(AgentProviderTurn)
                .where(and_(*conditions))
                .order_by(AgentProviderTurn.created_at, AgentProviderTurn.id)
            )
            rows = session.execute(stmt).scalars().all()
            result = []
            for row in rows:
                try:
                    messages = json.loads(row.messages_json or "[]")
                except json.JSONDecodeError as exc:
                    logger.warning(
                        "Invalid provider trace messages_json skipped for session %s turn %s: %s",
                        row.session_id,
                        row.id,
                        exc,
                    )
                    messages = []
                result.append({
                    "id": row.id,
                    "session_id": row.session_id,
                    "run_id": row.run_id,
                    "provider": row.provider,
                    "model": row.model,
                    "anchor_user_message_id": row.anchor_user_message_id,
                    "anchor_assistant_message_id": row.anchor_assistant_message_id,
                    "messages": messages if isinstance(messages, list) else [],
                    "messages_json": row.messages_json,
                    "contains_reasoning": row.contains_reasoning,
                    "contains_tool_calls": row.contains_tool_calls,
                    "contains_thinking_blocks": row.contains_thinking_blocks,
                    "must_roundtrip": row.must_roundtrip,
                    "estimated_tokens": row.estimated_tokens,
                    "created_at": row.created_at,
                })
            return result

    def _trim_agent_provider_turns(
        self,
        *,
        session: Session,
        session_id: str,
        provider: str,
        model: str,
        keep: int,
    ) -> int:
        old_ids_stmt = (
            select(AgentProviderTurn.id)
            .where(
                and_(
                    AgentProviderTurn.session_id == session_id,
                    AgentProviderTurn.provider == provider,
                    AgentProviderTurn.model == model,
                    AgentProviderTurn.must_roundtrip.is_(True),
                )
            )
            .order_by(AgentProviderTurn.created_at.desc(), AgentProviderTurn.id.desc())
            .offset(max(0, int(keep)))
        )
        old_ids = list(session.execute(old_ids_stmt).scalars().all())
        if not old_ids:
            return 0
        result = session.execute(
            delete(AgentProviderTurn).where(AgentProviderTurn.id.in_(old_ids))
        )
        return int(result.rowcount or 0)

    def upsert_conversation_summary(
        self,
        session_id: str,
        summary: str,
        covered_message_id: int,
        source_message_count: int,
        estimated_tokens: int,
    ) -> None:
        """Create or update the rolling summary for a conversation session."""
        with self.session_scope() as session:
            now = datetime.now()
            values = {
                "session_id": session_id,
                "summary": summary,
                "covered_message_id": int(covered_message_id or 0),
                "source_message_count": int(source_message_count or 0),
                "estimated_tokens": int(estimated_tokens or 0),
                "updated_at": now,
            }
            stmt = sqlite_insert(ConversationSummary).values(**values)
            session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["session_id"],
                    set_=values,
                )
            )

    def conversation_session_exists(self, session_id: str) -> bool:
        """Return True when at least one message exists for the given session."""
        with self.session_scope() as session:
            stmt = (
                select(ConversationMessage.id)
                .where(ConversationMessage.session_id == session_id)
                .limit(1)
            )
            return session.execute(stmt).scalar() is not None

    def get_chat_sessions(
        self,
        limit: int = 50,
        session_prefix: Optional[str] = None,
        extra_session_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        获取聊天会话列表（从 conversation_messages 聚合）

        Args:
            limit: Maximum number of sessions to return.
            session_prefix: If provided, only return sessions whose session_id
                starts with this prefix.  Used for per-user isolation (e.g.
                ``"telegram_12345"``).
            extra_session_ids: Optional exact session ids to include in
                addition to the scoped prefix.

        Returns:
            按最近活跃时间倒序的会话列表，每条包含 session_id, title, message_count, last_active
        """
        from sqlalchemy import func

        with self.session_scope() as session:
            normalized_prefix = None
            if session_prefix:
                normalized_prefix = session_prefix if session_prefix.endswith(":") else f"{session_prefix}:"
            exact_ids = [sid for sid in (extra_session_ids or []) if sid]

            # 聚合每个 session 的消息数和最后活跃时间
            base = (
                select(
                    ConversationMessage.session_id,
                    func.count(ConversationMessage.id).label("message_count"),
                    func.min(ConversationMessage.created_at).label("created_at"),
                    func.max(ConversationMessage.created_at).label("last_active"),
                )
            )
            conditions = []
            if normalized_prefix:
                conditions.append(ConversationMessage.session_id.startswith(normalized_prefix))
            if exact_ids:
                conditions.append(ConversationMessage.session_id.in_(exact_ids))
            if conditions:
                base = base.where(or_(*conditions))
            stmt = (
                base
                .group_by(ConversationMessage.session_id)
                .order_by(desc(func.max(ConversationMessage.created_at)))
                .limit(limit)
            )
            rows = session.execute(stmt).all()

            results = []
            for row in rows:
                sid = row.session_id
                # 取该会话第一条 user 消息作为标题
                first_user_msg = session.execute(
                    select(ConversationMessage.content)
                    .where(
                        and_(
                            ConversationMessage.session_id == sid,
                            ConversationMessage.role == "user",
                        )
                    )
                    .order_by(ConversationMessage.created_at)
                    .limit(1)
                ).scalar()
                title = (first_user_msg or "新对话")[:60]

                results.append({
                    "session_id": sid,
                    "title": title,
                    "message_count": row.message_count,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "last_active": row.last_active.isoformat() if row.last_active else None,
                })
            return results

    def get_conversation_messages(self, session_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        """
        获取单个会话的完整消息列表（用于前端恢复历史）
        """
        with self.session_scope() as session:
            stmt = (
                select(ConversationMessage)
                .where(ConversationMessage.session_id == session_id)
                .order_by(ConversationMessage.created_at)
                .limit(limit)
            )
            messages = session.execute(stmt).scalars().all()
            return [
                {
                    "id": str(msg.id),
                    "role": msg.role,
                    "content": msg.content,
                    "created_at": msg.created_at.isoformat() if msg.created_at else None,
                }
                for msg in messages
            ]

    def delete_conversation_session(self, session_id: str) -> int:
        """
        删除指定会话的所有消息

        Returns:
            删除的消息数
        """
        with self.session_scope() as session:
            session.execute(
                delete(AgentProviderTurn).where(
                    AgentProviderTurn.session_id == session_id
                )
            )
            session.execute(
                delete(ConversationSummary).where(
                    ConversationSummary.session_id == session_id
                )
            )
            result = session.execute(
                delete(ConversationMessage).where(
                    ConversationMessage.session_id == session_id
                )
            )
            return result.rowcount

    # ------------------------------------------------------------------
    # LLM usage tracking
    # ------------------------------------------------------------------

    def record_llm_usage(
        self,
        call_type: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        stock_code: Optional[str] = None,
    ) -> None:
        """Append one LLM call record to llm_usage."""
        row = LLMUsage(
            call_type=call_type,
            model=model or "unknown",
            stock_code=stock_code,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )
        with self.session_scope() as session:
            session.add(row)

    def get_llm_usage_summary(
        self,
        from_dt: datetime,
        to_dt: datetime,
    ) -> Dict[str, Any]:
        """Return aggregated token usage between from_dt and to_dt.

        Returns a dict with keys:
          total_calls, total_tokens,
          by_call_type: list of {call_type, calls, total_tokens},
          by_model:     list of {model, calls, total_tokens}
        """
        with self.session_scope() as session:
            base_filter = and_(
                LLMUsage.called_at >= from_dt,
                LLMUsage.called_at <= to_dt,
            )

            # Overall totals
            totals = session.execute(
                select(
                    func.count(LLMUsage.id).label("calls"),
                    func.coalesce(func.sum(LLMUsage.total_tokens), 0).label("tokens"),
                ).where(base_filter)
            ).one()

            # Breakdown by call_type
            by_type_rows = session.execute(
                select(
                    LLMUsage.call_type,
                    func.count(LLMUsage.id).label("calls"),
                    func.coalesce(func.sum(LLMUsage.total_tokens), 0).label("tokens"),
                )
                .where(base_filter)
                .group_by(LLMUsage.call_type)
                .order_by(desc(func.sum(LLMUsage.total_tokens)))
            ).all()

            # Breakdown by model
            by_model_rows = session.execute(
                select(
                    LLMUsage.model,
                    func.count(LLMUsage.id).label("calls"),
                    func.coalesce(func.sum(LLMUsage.total_tokens), 0).label("tokens"),
                )
                .where(base_filter)
                .group_by(LLMUsage.model)
                .order_by(desc(func.sum(LLMUsage.total_tokens)))
            ).all()

        return {
            "total_calls": totals.calls,
            "total_tokens": totals.tokens,
            "by_call_type": [
                {"call_type": r.call_type, "calls": r.calls, "total_tokens": r.tokens}
                for r in by_type_rows
            ],
            "by_model": [
                {"model": r.model, "calls": r.calls, "total_tokens": r.tokens}
                for r in by_model_rows
            ],
        }


# 便捷函数
def get_db() -> DatabaseManager:
    """获取数据库管理器实例的快捷方式"""
    return DatabaseManager.get_instance()


def persist_llm_usage(
    usage: Dict[str, Any],
    model: str,
    call_type: str,
    stock_code: Optional[str] = None,
) -> None:
    """Fire-and-forget: write one LLM call record to llm_usage. Never raises."""
    try:
        db = DatabaseManager.get_instance()
        db.record_llm_usage(
            call_type=call_type,
            model=model,
            prompt_tokens=usage.get("prompt_tokens", 0) or 0,
            completion_tokens=usage.get("completion_tokens", 0) or 0,
            total_tokens=usage.get("total_tokens", 0) or 0,
            stock_code=stock_code,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("[LLM usage] failed to persist usage record: %s", exc)


if __name__ == "__main__":
    # 测试代码
    logging.basicConfig(level=logging.DEBUG)
    
    db = get_db()
    
    print("=== 数据库测试 ===")
    print(f"数据库初始化成功")
    
    # 测试检查今日数据
    has_data = db.has_today_data('600519')
    print(f"茅台今日是否有数据: {has_data}")
    
    # 测试保存数据
    test_df = pd.DataFrame({
        'date': [date.today()],
        'open': [1800.0],
        'high': [1850.0],
        'low': [1780.0],
        'close': [1820.0],
        'volume': [10000000],
        'amount': [18200000000],
        'pct_chg': [1.5],
        'ma5': [1810.0],
        'ma10': [1800.0],
        'ma20': [1790.0],
        'volume_ratio': [1.2],
    })
    
    saved = db.save_daily_data(test_df, '600519', 'TestSource')
    print(f"保存测试数据: {saved} 条")
    
    # 测试获取上下文
    context = db.get_analysis_context('600519')
    print(f"分析上下文: {context}")
