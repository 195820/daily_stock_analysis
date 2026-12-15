# GOT 待实施清单

> 更新：2026-12-15。旧 backlog 的已实施/已作废历史已清理；本表只保留当前仍需推进的事项。

| 事项 | 当前状态 / 前置 |
| --- | --- |
| **Node 2/3/4/6 v2.0 运行期验收** | Node 2 Ind-1+Con-A2、Node 3 v2.0、Node 4 v2.0、Node 6 `v5_defensive` 已落码；需用 13:30 fresh 快照连续积累真实交易日，观察 Node 3/4/6 的稳定性和供数质量（见 [`verification.md`](verification.md)）。 |
| **Node 2 绝对召回 / 成分股回补** | 绝对召回 <80% 的前提仍待重新裁决；2026 OOS 已被研究消耗，禁止在 `2026-01-01..2026-11-09` 调参重跑。等新证据（fresh window 或新的硬资金数据源）后再立研究计划。 |
| **Node 7 持仓 LLM 复核影子** | `GOT_HOLDINGS_LLM_REVIEW_SHADOW` 缺省开启，目标 15–20 新鲜交易日/≥15 个触发样本，到期 2027-01-31；判读见 [`verification.md`](verification.md)。 |
| **30m 13:30 实时增量性能** | 12-10 干跑 241.35s，超过 150s 门禁；`run_local_daily_got` 默认走 `observed_30m_t1`，仅 `--with-30m-1330` 显式拉增量。需优化后再考虑默认打开。 |
| **ECS/本地一致性核对** | 本地删除了已退役研究模块与旧文档；ECS 部署同步范围以 `deploy/systemd/` 与发布记录为准，同步前先核对运行时文件清单，避免带入仅研究用模块。 |

## 暂不做

- 纯量价/行为 Top-K 多头选股、窄孔径高召回优化、板块技术面配额凑数：已证伪，见 [`RESEARCH_REDLINES_AND_ASSETS.md`](RESEARCH_REDLINES_AND_ASSETS.md)。
- 旧版已退役影子线/旧架构不重新引入；历史内容不再在现行文档披露。
