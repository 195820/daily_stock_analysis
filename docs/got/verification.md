# GOT 待验证 / 影子期清单

> 更新：2026-12-15。旧版已退役影子线与历史读数已清理；当前只保留生效中的验证事项与 2026-12-10 基线。

## 当前生效影子（登记真源：`src/got/shadow_registry.py`）

| 键 | 类型 | 状态 | 判据 / 到期 |
|---|---|---|---|
| `GOT_HOLDINGS_LLM_REVIEW_SHADOW` | gate / forward_only | **shadow**（缺省 `1`） | Node 7 对 `alert/reduce` 且未硬止损的持仓做局部 LLM 复核，只留痕不改决策；目标 ≥15 样本 / 15–20 新鲜日，对比触发后 5 日回撤规避与误杀率；expiry `2027-01-31` |
| `GOT_THEME_LEDGER` | trace / backtestable | trace（缺省 `off`，生产可设 shadow） | `theme_ledger.json` + `theme_watch_shadow` 主题观察提醒；不参与评分/候选/仓位 |
| `GOT_ATTENTION_SHADOW` | trace / forward_only | trace | 新热榜元数据多平台同题抽检；纯观测 |
| `GOT_ANTIBIAS_SHADOW` | trace / backtestable | trace | 反偏见层 `counter_thesis` 留痕；纯观测 |
| `GOT_AUDIT_ENABLED` | trace / n/a | trace | `--got-audit` 只读复盘，不是决策 gate |

已关闭/已退役（不再计转正天数）：`AGENT_STOCK_REVIEW_SHADOW`、`INTRADAY_GATE_SHADOW`、`GOT_REGIME_JUMP_SHADOW`、`GOT_FAMILY_EMBED_FALLBACK`、`GOT_NEWS_SHORTLIST_QUOTA`、`SECTOR_ALIGN_SHADOW`。机器检查：

```bash
python scripts/check_shadow_registry.py --fail-on-expired
```

## 2026-12-10 真实 13:30 快照基线

来源：`data/got_daily/20261210/` 与 Phase 1 smoke 修复后首次真实 13:30 快照（非收益/胜率证据）。

| 项 | 读数 |
|---|---|
| 孔径/分类 | 62；0 actionable / 42 caution / 20 watch / 287 exclude |
| 相位 | probing 25 / climax 22 / fading 11 / silent 4 |
| Step 5 | 32（0 resonance / 12 logic / 20 watch）；30 pre-caution = 20 climax soft + 10 probing cap |
| 唤醒/技术卡 | woken 880361 种植业、880468 港口；dormant 卡 2 张、假 dormant 0 |
| Pull | 10 板 / 18 行 / deduped 3；Step 5 覆盖 4/32 |
| 证据闭包 | 81 allowed = 42 ledger + 32 cap + 7 news；32 verdict 全 kept；证据丢弃/跨板/仅资金/空索引/闭包缺失全 0 |

### 30m 管道（D2，2026-12-10）

- 11-10 至 12-10 回补 5,225 只（5,224 ok / 1 empty）、959,992 bars、119,999 factor rows；主库 11-09 旧 qfq 行保留未改写。
- 12-10 `--mode intraday-1330` 干跑 241.35s，超过 150s 门禁；`run_local_daily_got` 默认 `observed_30m_t1`，仅 `--with-30m-1330` 显式拉 13:30 增量。
- 12-10 供数用主库完整 8 根按 13:30 截断，basis=`observed_30m_1330`、resolved 5,222；11-09 parity 5,207 只，`max|Δ|=0.0`。
- `pct_neg_surge` / `neg_vol_surge_ret_15d` 非空 5,222/5,934；`distribution_risk` 非空 276/339（observed 276、partial 63，63 个 partial 保持 NA 不伪造 0%）；`veto_red` 221/5,934（3.72%）。

### D2 方案 B 切换（2026-12-15）

- 生产缺省 `vol_surge_ret_15d` 改由 `defensive_supply.compute_daily_vol_surge_proxy` 基于日线 + 13:30 快照计算（最近 15 个交易日、成交额最高 20% 日收益均值；`basis=daily_proxy_1330`，历史不足 `missing`/`None` 不填 0）；collector `--vol-surge-mode` 缺省 `daily_proxy`，30m 库仅在显式 `--vol-surge-mode 30m` / 离线 parity 使用，不再作为 13:30 生产依赖。
- 供数自动计算板块 MA60 位置（`compute_board_position_ma60`：成分股 60 日收盘偏离中位数 + 截面 midrank，至少 20 个有效收盘）；`meta` 落 `status=ok`、`board_position_source=daily_ma60`（调用方传入为 `caller`）、`vol_surge_basis`、`vol_surge_resolved`。

## 待验证事项

1. **Node 2/3/4/6 v2.0 运行期验收**：使用 fresh 13:30 快照连续运行，确认 Node 3 资金博弈供数、Node 4 台账/证据闭包、Node 6 `v5_defensive` 硬删/软 caution/唤醒与 `watch_alerts` 稳定；不以 2026 OOS 调参。
2. **Node 7 持仓 LLM 复核影子**：按 `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 判据积累 15–20 个新鲜交易日；缺省关闭键 `=0` 零 LLM 调用。
3. **30m 13:30 增量性能（可选口径）**：241s > 150s 门禁；D2 方案 B 切换后不再作为生产缺省依赖，仅在显式 `--vol-surge-mode 30m` / 离线 parity 场景评估。

## 口径提醒

- 本页只记录待验证事项与实测读数，不做达标判定；达标/退役由项目负责人裁决。
- 旧版影子线（3b/4.1/GATE-1/4b/T1/T1-H/MEG/FTS/FXG/GATE-2 等）已随 Node 6/7 v2.0 退役并从渲染/登记清理，不再累计或披露。
