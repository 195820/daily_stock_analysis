# Daily Stock Analysis (DSA)

> A股智能分析系统：多数据源行情、个股分析与 GOT 市场决策系统（Node 1–7）、选股流水线、持仓管理与通知。

## 开发规则

**→ 规则唯一真源：[`docs/AGENTS.md`](docs/AGENTS.md)（本文件为生态兼容入口，不重复治理细节）**

- `.env` 中的 API key 仅供应用运行时读取；AI agent / 临时脚本禁止读取或借用（含 `export OPENAI_API_KEY=...`）发起 LLM/embedding 调用。离线审计需模型时必须由用户显式授权（如 `--allow-llm` / `GOT_AUDIT_ALLOW_LLM=1`）。
- 未经明确确认，不执行 `git commit` / `git tag` / `git push`。
- 新增配置项同步 `.env.example` 与对应文档；用户可见行为/CLI/API 变化同步 `docs/CHANGELOG.md`。
- 文档归档只保留 `docs/got/archive/README.md` 的基础索引；失效架构与历史过程稿正文不再保留或披露。
- 新增/保留 `*_SHADOW` 或 `MODE=shadow` 前，按 `docs/AGENTS.md`「影子模式治理」四问自检并登记到 `src/got/shadow_registry.py`；到期默认退役。
- 长时间运行命令（`python main.py --got`、`--screener`、本地每日 runner）必须使用 `timeout: 0` 执行；不要用默认短超时中断。

---

## 当前 GOT 架构（截至 2026-12-15）

```
Phase 1（并行 / 串行）
  tech_path: Node 1 大盘 → Node 2 板块 → Node 3 资金面
  data_path: Node 4 消息面 ‖ Node 5 情绪面
                   ↓
  Node 6 聚合（v5_defensive 唯一核心）
                   ↓
  archive_daily_run() → data/got_daily/YYYYMMDD/
Phase 2
  Node 7 统一决策（v2.0 薄壳：风控执行 + 确定性持仓处置 + 容量中军选股 + 等权配仓）
                   ↓
  decision_plan（trade_plans 装配/对账） + 归档 + P6 兑现追踪 + 通知
```

| 节点 | 当前入口 / 实现 | 关键输出 |
|---|---|---|
| Node 1 大盘 | `src/got/nodes/market_analysis.py` | `MarketContext`：regime、attack_power、波动率与仓位上限 |
| Node 2 板块 | `src/got/nodes/sector_analysis.py` → `src/got/node2/` | Ind-1+Con-A2 分层（`GOT_NODE2_TIER_SCHEME=ind1_cona2` 缺省，314 板块）；`features` / `candidate_universe` / `diagnostics` / `sector_tiers`；30m 因子 `node2/intraday_30m_factors.py`（复用 `v7/intraday_window.py` 冻结 117 根 13:30 窗口） |
| Node 3 资金面 | `src/got/nodes/capital_analysis.py` → `src/got/node3/` | v2.0 零 LLM 资金博弈观测（`GOT_NODE3_GAME_ENGINE=1` 缺省）：314 `board_code` 迁徙、位置轴聚合、两融缓存、五态 `probing/confirming/climax/fading/silent`、`semantic_card` / 持仓 alerts |
| Node 4 消息面 | `src/got/nodes/news_analysis.py` → `src/got/node4/` | v2.0 事实催化与潜伏事件供数（`GOT_NODE4_V2_ENABLED=true` 缺省）：314 词表四桶抽取、`node4_board_ledger` 30 天台账、发酵簇、负面门禁、公告/商品、证据闭包 `evidence_ids` |
| Node 5 情绪面 | `src/got/nodes/sentiment_analysis.py` | `SentimentContext`：情绪阶段/持续性/恐贪指数/动量 |
| Node 6 聚合 | `src/got/nodes/aggregator.py` → `src/got/node6/` | `v5_defensive.py` + `semantic_verify.py` + `regime.py` 唯一核心；硬删仅 `veto_shell` + Node4 实质利空，其余降级为软 caution；双轴小池；持仓 `board_codes` 穿透休眠；Fail-Closed 语义核验；输出 `UnifiedContext.node6_v5_meta` / `watch_alerts` / `confirmed_sectors`，落 `node6_v5_defensive.json` |
| Node 7 决策 | `src/got/nodes/portfolio_decision.py` → `src/got/node7/` | v2.0 薄壳：`adapter` / `risk` / `holdings_review` / `selector` / `allocator`；回撤分级缩放 + 单股 15%/单板块 30% 上限 + 负权益防护；确定性持仓处置 + thesis 四态 + LLM 复核影子；PIT 成分内等权容量中军；输出 `PortfolioDecision` 并装配 `trade_plans` |
| 编排/归档 | `src/got/orchestrator.py` / `archive.py` / `persistence.py` | 交易日校验、并行调度、节点归档 `data/got_daily/YYYYMMDD/`、`reasoning.md`、EMA/跨日上下文与监控 |

### 数据供给与运行链路

- **13:30 新鲜数据链**：`scripts/archive_pit_tdx_snapshot.py --refresh` 归档 TDX PIT 成分 → `scripts/collect_intraday_1330_snapshot.py --build-supply` 生成 `data/intraday_1330/` 快照与 `data/defensive_supply/YYYY-MM-DD.json` → `main.py --got`。
- **30m 增量存储**：`scripts/update_intraday_30m_store.py`（backfill / intraday-1330 / eod）写入 `data/_intraday_30m/`；底层复权/存储/XDXR 辅助位于 `src/got/v6/{adj_factor,store,xdxr}.py`，窗口公式位于 `src/got/v7/intraday_window.py`。
- **本地串联 runner**：`scripts/run_local_daily_got.py`（默认 t1 30m 口径；`--with-30m-1330` 显式拉 13:30 增量）。
- **部署**：`deploy/systemd/dsa-intraday-1330.service` 顺序执行 `collect_intraday_1330_snapshot.py --build-supply && main.py --got`；另有 `dsa-pit-tdx`、`dsa-news-collect`、`dsa-got`、`dsa-bot` 单元。

### 持久化与观测

- **文件**：`data/got_daily/YYYYMMDD/`（节点 JSON、`unified.json`、`portfolio_decision.json`、`node6_v5_defensive.json`、`defensive_supply.json`、`reasoning.md`、`trading_recommendations.md` 等）、`data/aggregator_contexts/`、`data/got_timeseries/monitoring.json`、`data/pit/tdx/`、`data/defensive_supply/`、`data/intraday_1330/`、`data/_intraday_30m/`。
- **SQLite**：`data/stock_analysis.db` 核心表含 `trade_plans`、`holding_thesis_snapshots`、`node4_board_ledger`、`catalyst_events`、`node4_events`、`node4_raw_news`、`catalyst_realizations` 等。
- **影子/观测**：`src/got/shadow_registry.py` 是登记唯一真源。当前生效 gate 影子为 `GOT_HOLDINGS_LLM_REVIEW_SHADOW`（Node 7 局部 LLM 持仓复核，落 `portfolio_decision.json#holdings_llm_review_shadow`）；`GOT_THEME_LEDGER` 为 trace（`theme_ledger.json` + 主题观察提醒）；其余条目为 off / trace / converted，到期按治理退役。`reasoning.md` 末尾「🧪 影子模式观测」只渲染当前生效线。

---

## 目录结构（GOT 相关）

```
src/got/
├── orchestrator.py / archive.py / persistence.py / schemas.py
├── catalyst_calendar.py / catalyst_config.py / catalyst_realization.py
├── decision_plan.py / holdings_context.py / news_feeds.py / indicators.py
├── nodes/                    # Node 1-7 入口（薄封装/编排）
├── node2/                    # 板块供数、Ind-1+Con-A2、30m 因子、行业/主题/相位
├── node3/                    # 资金博弈：flow_base / position_game / netflow / state_machine / margin_cache
├── node4/                    # 消息事实引擎：vocabulary / lexicon / buckets / ledger / negative / announcements / commodity / pull / pipeline
├── node6/                    # v5_defensive 唯一核心：policy / evidence / identity / flow_lookup / regime / semantic_verify / v5_defensive
├── node7/                    # adapter / risk / holdings_review / selector / allocator
├── v6/                       # 30m 数据辅助：adj_factor / store / xdxr
└── v7/                       # 仅保留 intraday_window（冻结 13:30 30m 窗口）
```

---

## 常用命令

```bash
# 绝对 conda python（推荐）
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe main.py --got
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe main.py --screener
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe main.py --got-audit
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe main.py --got-intraday --intraday-time 1330

# 数据供给
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe scripts/archive_pit_tdx_snapshot.py --refresh
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe scripts/collect_intraday_1330_snapshot.py --build-supply
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe -m src.got.node3.margin_cache --date YYYY-MM-DD

# 回归测试（仓内 .venv）
.venv/Scripts/python.exe -m pytest -q
```

## 文档入口

- GOT 现行文档导航：[`docs/got/README.md`](docs/got/README.md)
- 架构现状：[`docs/got/architecture.md`](docs/got/architecture.md)
- 待实施 / 待验证：[`docs/got/backlog.md`](docs/got/backlog.md) / [`docs/got/verification.md`](docs/got/verification.md)
- 研究红线：[`docs/got/RESEARCH_REDLINES_AND_ASSETS.md`](docs/got/RESEARCH_REDLINES_AND_ASSETS.md)
- 归档索引（仅索引，不存历史正文）：[`docs/got/archive/README.md`](docs/got/archive/README.md)
- 全局文档索引：[`docs/INDEX.md`](docs/INDEX.md)
