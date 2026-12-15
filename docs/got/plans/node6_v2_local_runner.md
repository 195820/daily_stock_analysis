# 本地每日 GOT Phase 1 串联运行器

> 对应实施计划：[`GOT_NODE6_V2_0_20261208.md`](GOT_NODE6_V2_0_20261208.md) Step 3「新增本地每日串联运行脚本」。
> 脚本：`scripts/run_local_daily_got.py` · 测试：`tests/test_run_local_daily_got.py`

## 1. 用途

在一个命令内完成 Node 6 v2.0 新鲜窗口（fresh window）蓄水所需的本地前置数据与 Phase 1：

1. **13:15 PIT 归档**：`scripts/archive_pit_tdx_snapshot.py --date <date> --refresh`
   （或 `--reuse-local-pit` 走归档脚本 `--allow-stale`，不主动 refresh）；
2. **两融缓存刷新**：`python -m src.got.node3.margin_cache --date <date> --days-back 3`
   （失败只告警，不终止整轮）；
3. **防御供数构建**：`scripts/build_defensive_supply.py --date <date> --constituents <PIT 成分表>`；
4. **GOT Phase 1**：`GOTOrchestrator(use_mock=False).run(check_date=<date>, phase1_only=True)`。

所有子进程用 `sys.executable` 启动、`cwd` 固定为仓库根目录；Phase 1 期间临时把
`GOT_DEFENSIVE_SUPPLY_DATE` / `GOT_NODE2_TIER_DATE` 钉到 `--date`，保证补跑历史日时
Node 2 挂载的是当日供数快照而不是今天。

## 2. 前置条件

- Windows 下使用项目 conda 环境（`.env` 的 key 只在应用运行时读取，脚本本身不读 `.env`）；
- 仓库根目录可写：`data/pit/tdx/`、`data/defensive_supply/`、`data/got_daily/`、`data/aggregator_contexts/`；
- `--refresh` 需要 TDX 源可达；离线环境请显式传 `--reuse-local-pit`；
- `data/_replay/v7_panel.parquet` 是供数构建的本地面板输入（脚本不会自行下载）；`--date` 必须在该 parquet 中存在当日行，否则供数构建会 fail-fast，runner 在 Phase 1 前拒绝执行（不会用旧面板冒充当日）。

## 3. 用法

```bash
# 默认今天：13:15 PIT -> 两融 -> 13:30 抓取并构建供数 -> Phase 1
# 必须在 13:30 窗口内执行；窗口外 collector 会拒绝抓取
python scripts/run_local_daily_got.py

# 指定日期；复用本地 PIT 缓存（--allow-stale：仍从本地 TDX parts 重建成分表，不是通用离线模式）
python scripts/run_local_daily_got.py --date 2026-12-09 --reuse-local-pit

# 历史回放：日期非今天时自动走 v7_panel 供数；也可显式强制
python scripts/run_local_daily_got.py --date 2026-11-09 --panel-supply

# 只跑 GOT（前置数据已就绪）
python scripts/run_local_daily_got.py --date 2026-12-09 --skip-pit --skip-margin --skip-supply

# 重置跨日基线后跑新一轮新鲜窗口
python scripts/run_local_daily_got.py --date 2026-12-09 --reset-context
```

| 参数 | 行为 |
| :--- | :--- |
| `--date YYYY-MM-DD` | 运行日期，缺省今天；非法日期 argparse 直接报错 |
| `--skip-pit` | 跳过 PIT 归档 |
| `--skip-margin` | 跳过两融缓存刷新 |
| `--skip-supply` | 跳过防御供数构建 |
| `--panel-supply` | 强制用 `v7_panel.parquet` 构建供数（历史回放）；今天缺省走 13:30 collector |
| `--reuse-local-pit` | PIT 步骤复用本地缓存（归档脚本 `--allow-stale`）而非 `--refresh` |
| `--reset-context` | 运行前把 `previous_context_*.json` 与 `ema_baseline.json` 移入 `data/aggregator_contexts/_reset_<UTC 时间戳>/` |
| `--no-phase2` | 兼容保留；本脚本始终只跑 Phase 1 |

## 4. 为什么只跑 Phase 1

- 本轮重构范围是 Node 6 v2.0，Node 7 / Phase 2 明确 Out of Scope；Phase 2 的旧消费口径
  （`actionable` / `top_n` / 埋伏表）尚未对齐，跑它只会制造噪声归档。
- `phase1_only=True` 由编排器跳过 Phase 2、P6 兑现检测与语义记忆兑现，Phase 1 归档
  （`data/got_daily/YYYYMMDD/`）照常落盘。
- 新鲜窗口验收需要的是每日 Phase 1 产物（`regime`、`final_position_limit`、
  v5 `actionable/watch`、`watch_alerts`、`verify.llm_status`），这些全部来自 Phase 1，
  与是否跑 Phase 2 无关。

## 5. `--reset-context` 警告

- **只移动、不删除**：旧文件全部进入 `_reset_<UTC 时间戳>/`，可随时人工回滚。
- 重置后 `previous_context_*` 与 `ema_baseline.json` 从零开始，regime 状态机、跨日
  信号、EMA 基线的连续性会中断；**只在开启新一轮独立新鲜窗口时使用**，不要在日常
  连续运行中随手加。
- 同一 UTC 秒内重复执行会自动追加 `_1`、`_2` 后缀，不会覆盖已有归档目录。
- 未传 `--reset-context` 时脚本不会改动任何跨日上下文。

## 6. 失败语义

| 步骤 | 非零退出 |
| :--- | :--- |
| PIT 归档 | **fail fast**：打印捕获的 stderr 后终止，不带着错日成分表继续 |
| 两融缓存 | 仅警告，继续供数与 Phase 1 |
| 13:30 供数 | **fail fast**：非 13:30 窗口、无当日新鲜快照、PIT 成分表缺失或 `stocks=0` 均拒绝继续 |
| 回放供数（`--panel-supply`） | **fail fast**：`v7_panel` 无目标日期行或 `stocks=0` 时拒绝写盘 |
| GOT Phase 1 | 打印可读错误并返回 1（非交易日也会在此报错） |

当日 13:30 链路强制 `--require-fresh`，不会用 bootstrap 暖机面板或可变静态成分表；
只有历史回放（非今天日期或显式 `--panel-supply`）才回退 `data/_replay/` 元数据，
并在 stderr 打一行警告；看到该警告说明该次结果不能作为 PIT 前瞻验收证据。

## 7. 终端摘要

运行结束打印：`regime`、`final_position_limit`、v5 counts、`alert/reduce` 持仓预警、
语义核验 `status` / `llm_status`，以及 `data/got_daily/YYYYMMDD/` 与当日 v5 产物路径。
摘要由 `src.got.node6.v5_defensive.render_defensive_summary` 渲染；脚本从
`unified.node6_v5_meta` 与 `confirmed_sectors/holdings_intel` 重建 payload，
字段为空时只降级展示，不阻断运行。

## 8. 新鲜窗口验收用法

连续 15–20 个真实交易日：

```bash
python scripts/run_local_daily_got.py --date <交易日> --reset-context   # 仅首日
python scripts/run_local_daily_got.py --date <交易日>                  # 其后每日
```

- 首日重置一次即可，后续保持跨日上下文连续；
- 每日检查终端摘要的 `llm_status`、`actionable/watch` 数量与持仓 `alert/reduce`；
- 验收证据只认 `data/got_daily/` 中带当日 PIT/供数来源标记的产物，回退 replay
  成分表的日期不得计入新鲜窗口。
