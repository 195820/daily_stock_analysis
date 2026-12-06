# GOT Node 2 raw-unit GBDT 诊断（2026-11-29）

- 状态：diagnostic；不是新确认
- 动机：验证“71 组组内平均是否稀释信号”
- 脚本：`scripts/audit_node2_raw_unit_gbdt.py`
- JSON：`data/_replay/node2_raw_unit_gbdt.json`
- 设置：同 GBDT 配置（depth3/lr0.05/200/l2=1/early_stopping=False），
  特征从 71 个组分数换成 **80 个 canonical 单元原始 rank**；4 折 purged CV。

## 结果

| 特征 | CV P@30 | 2026 P@30 | Δ vs ma60 |
|---|---:|---:|---:|
| 71 组分数 | 12.906% | 18.694% | +2.01pp |
| **80 单元原始 rank** | **13.713%** | **18.761%** | **+2.08pp** |
| ma60 | 12.099% | 16.683% | — |
| 80 单元等权 | 12.137% | 15.913% | — |

- 2026 CI vs ma60：**[−2.56, +6.48]**，p=0.191；仍不显著。
- 组内平均的代价：CV **−0.81pp**，OOS **−0.07pp**。

## 结论

1. **组压缩确实有一点稀释**，但只在 CV 上明显（0.8pp），OOS 几乎不变；
   它不是 Node 2 的主要瓶颈。
2. 主要瓶颈仍是**特征基/regime**：80 单元 GBDT 的 OOS 仍约 18.8%，
   +2pp 量级、CI 跨 0。
3. 当前更优候选应改为 **80 单元 raw-unit GBDT**（CV 更高、OOS 持平）；
   但仍是 `eligible_for_fresh_confirmation`，不是确认。
4. 经典低波动 2026 的 21% 是 regime 翻转（train IC −0.08），
   不是可训练信号，不能拿它当“技术面更强”的证据。

## 影响

- 候选配置更新：80 单元 + GBDT（depth3/lr0.05/200/l2=1/early_stopping=False）；
- 2026 仍是 diagnostic；fresh window 2026-11-09 之后 ≥60 交易日；
- 生产零改动。
