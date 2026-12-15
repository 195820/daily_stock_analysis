# GOT 研究红线与保留资产

> 更新：2026-12-15。旧研究预注册/报告正文已清理，仅保留当前约束与可复用资产路径。

## 1. 已证伪 / 封存方向

| 方向 | 结论 |
|---|---|
| 个股纯量价/行为 Top-K 多头 | 多轮 OOS 与 48 组策略均未过闸（多数 Sharpe 为负）；停止该方向 |
| 窄孔径高召回漏斗 + 反向 vol_20d 召回器 | Recall/Lift 输给简单基线，D1 负尾不能冒充多头；停止 |
| 板块技术面窄孔径截断与配额凑数 | K30 召回低、tie_rate 高、72 因子多子集未过闸；停止在窄孔径内调技术因子 |
| 板块去技术面召回（v4） | H1 仍 FAIL；不接生产 |
| 13:30 板块单日微观替换（M3）与滞后宽度自动仓位（M1/M2） | Gate FAIL；不接生产 |

## 2. 方法论红线

1. **2026 Locked OOS 已消耗**：`2026-01-01..2026-11-09` 已被多轮研究使用；禁止在该窗口调参、搜阈值或重跑新公式。新证据必须来自 fresh window（2026-11-09 之后 ≥60 日）或前瞻样本。
2. **因果与 PIT**：禁止拿 2026 测 2025；训练/验证/测试保持时间单向；历史回测禁用静态概念表 `block_gn.dat`，只用稳定行业分类或每日 PIT 快照。
3. **三类统计错觉**：尾部裁剪不等于选股有效（必须报告全样本与成本后净值）；禁止用 1D RankIC 门筛条件交互；禁止把 D1 负尾当多头。
4. **LLM 宽表**：禁止把数百板块浮点宽表直接交给 LLM 生成全量长文；截断/解析失败不构成模型判断。

## 3. 保留的数据与工程资产

| 资产 | 位置 | 说明 |
|---|---|---|
| PIT XDXR / 复权因子 | `src/got/v6/xdxr.py`、`src/got/v6/adj_factor.py` | 30m 增量管道的 XDXR/复权纯函数 |
| 30m 存储 | `src/got/v6/store.py`、`scripts/update_intraday_30m_store.py` | 月度 Parquet 分区、13:30 截断、回补 |
| 13:30 冻结窗口 | `src/got/v7/intraday_window.py`、`src/got/node2/intraday_30m_factors.py` | 117 根/80 根/10 日冻结口径；线上 Node 2 30m 因子唯一实现 |
| 13:30 快照与供数 | `scripts/collect_intraday_1330_snapshot.py`、`scripts/build_defensive_supply.py` | fresh 快照 + Node 2 供数；生产 13:30 服务入口 |
| PIT 成分归档 | `scripts/archive_pit_tdx_snapshot.py` | 每日 TDX PIT 成分与 manifest |
| 双时点资金流 | `scripts/collect_daily_stock_flow.py` | 13:25 / 15:35 采集与尾部文件 |
| 离线数据缓存 | `data/_replay/`、`data/_intraday_30m/` | 被 `.gitignore` 忽略，不入库；需按需重建 |

保留模块只保证口径与管道不变，不证明 alpha。新增研究前先对照本页红线；旧研究档案不再保留正文。
