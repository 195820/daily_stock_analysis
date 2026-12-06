# GOT Node 2 技术因子缺口审计（2026-11-28）

- 状态：**research_only**；不切生产、不写 DB/归档、不新增因子
- 范围：Node 2 板块级日频 OHLCV + 涨跌家数；只讨论技术/价量因子
- 当前因子：47 个（52 个原始因子剔除 5 个 `e_family_*`）
- 目的：回答“经典技术因子还有没有遗漏”，并给出优先级，不是直接扩充因子池

## 1. 结论先说

**有遗漏，而且不少。**

当前 47 个因子主要是：

- 宽度/涨跌家数（8）
- Node 2 已有价量层（11）
- 均线/动量/ATR/OBV/价量相关（12）
- 库函数 MACD/BOLL/ADX/价量（4）
- 启动/埋伏残差（11）
- 市场相对（1）

它覆盖的是**自定义的价量 + 宽度 + 启动/埋伏**，不是完整经典技术指标库。
相对于 TA-Lib 的经典函数集和 A 股 198 技术因子库，缺口主要在：

1. **摆动指标**：RSI、KDJ、CCI、Williams %R、ROC 多周期、TRIX、CMO、TSI、UO、AO、KST、StochRSI；
2. **趋势方向**：+DI/−DI、ADXR、Aroon、Vortex、PSAR、Ichimoku、SuperTrend、Donchian、Keltner；
3. **资金流/量价**：MFI、CMF、Chaikin AD Osc、Force Index、EOM、KVO、PVT、NVI/PVI、RVOL、VWAP 偏离、量能 RSI/量能震荡；
4. **波动/尾部**：已实现波动、下行波动、偏度/峰度、Parkinson/Garman–Klass、最大回撤、Ulcer、beta/特质波动；
5. **价格位置/锚定**：52 周高低点、Donchian 位置、%B、收盘位置、跳空/隔夜、区间扩张；
6. **趋势质量**：滚动回归斜率/R²、效率系数、方差比、Hurst/熵、自相关；
7. **宽度扩展**：TRIN/ARMS、McClellan、涨跌量比、新高新低扩散（当前只有涨跌家数/AD 类）；
8. **形态/微观结构**：K 线形态、Amihud、换手率水平、零成交、Roll 价差。

## 2. 当前因子覆盖

| 类别 | 当前已有 | 说明 |
|---|---|---|
| 宽度 | AD 斜率、宽度动量 5/10、thrust、persistence、价格背离 20/5、balance | 宽度较丰富，但缺成交量宽度/TRIN/新高低扩散 |
| 趋势 | MA20 斜率、MA 排列、RRG 20、MACD score、ADX14 | 有强度，缺方向（+DI/−DI）、Aroon、趋势质量 |
| 摆动 | 无 RSI/KDJ/CCI/WR | 明显缺口 |
| 动量 | mom10、mom60、accel、reversal5、ROC 等价 | 有动量，缺多周期 ROC/TRIX/TSI |
| 量价 | OBV 斜率、PV 相关、量比、量能扩张、AD 确认 | 缺 MFI/CMF/Force/EOM/PVT/VWAP |
| 波动 | ATR14、vol20、BB 宽度、VCV | 缺下行波动/偏度/回撤/Ulcer |
| 位置 | high20 距离、低位置 60、new high count20 | 缺 52 周高低点、Donchian、%B |
| 形态 | 无 | 板块级 K 线形态意义弱，低优先 |
| 微观结构 | 无 | 数据只有 OHLCV/amount/breadth，权限有限 |

## 3. 经典来源

- **TA-Lib** 的函数分类是经典指标全集的事实标准：Momentum（RSI/STOCH/CCI/MFI/ADX/AROON/TRIX/ULTOSC/VORTEX/WILLR 等）、Overlap（BBANDS/DONCHIAN/ICHIMOKU/KC/SAR/SUPERTREND 等）、Volume（AD/CMF/EFI/EMV/KVO/OBV/PVT/VWAP 等）、Volatility（ATR/BBW/NATR/PERCENTB/RVI 等）、Statistic（BETA/CORREL/KURTOSIS/LINEARREG/SHARPE/SKEW 等）。  
  https://ta-lib.org/functions/
- **BigQuant A 股 ta_198**：198 个传统技术因子，明确覆盖 MACD、KDJ、BOLL、RSI、CCI、BIAS、OBV、VR、PSY、MFI、CR、ARBR 等；分六类：量能、情绪、趋势均线、震荡、极值位置、量价交互。  
  https://bigquant.com/data/datasources/cn_stock_factors_ta_198
- **Zeng, Marshall, Nguyen & Visaltanachoti (2023)**：14 个广泛记录的技术指标可解释截面收益，且在控制动量/规模/BM/投资/盈利后仍显著。  
  https://ideas.repec.org/a/eee/glofin/v56y2023ics1044028322000837.html
- **华泰 101 个技术因子**：A 股日频价量技术因子测试（研报）。  
  https://crm.htsc.com.cn/doc/2019/10750101/dae9cd9e-c2cd-4f05-bb6c-e5ac8d216d3d.pdf
- **东北证券 32 个技术指标择时**：指数择时，不是截面选股；用于指标分类参考。  
  https://nesc.cn/timerfiles/upload/report/2023/11/14/15813317.pdf

## 4. 缺口优先级

### P0：最可能带来新增信息，数据现成

| 因子 | 经典定义 | 当前缺口 | 主要风险 |
|---|---|---|---|
| RSI14 / RSI6 | `100-100/(1+RS)`，RS=平均涨幅/平均跌幅 | 无 RSI | 与 MA bias/mom 高相关 |
| KDJ_J9 | `RSV=(C-L9)/(H9-L9)`；K/D 平滑；`J=3K-2D` | 无 KDJ | 与 high20 距离/短期动量相关 |
| CCI20 | `(TP-MA(TP,20))/(0.015*平均绝对偏差)` | 无 CCI | 与 RSI/KDJ 高相关，选一个代表 |
| Williams %R14 | `(H14-C)/(H14-L14)` | 无 WR | 与 KDJ 同源 |
| MFI14 | 正/负资金流比率 | 无量价资金流 | 与 OBV/量比相关 |
| CMF20 | `sum(((C-L)-(H-C))/(H-L)*V,20)/sum(V,20)` | 无 CMF | 与 MFI/OBV 相关 |
| +DI/−DI (DMI) | `100*EMA(±DM,14)/ATR14` | 只有 ADX，没有方向 | 与 MA 排列/动量相关 |
| 52 周高点距离 | `C/max(H,250)-1` | 只有 high20 | 长周期锚定，和 mom60 不同 |
| Donchian 位置 20/60 | `(C-Ln)/(Hn-Ln)` | 无 | 与 high20/低位置相关 |
| 已实现/下行波动 | `std(r,20/60)`、下行半方差 | 只有 vol20/ATR | 与 vol20 高相关 |
| 最大回撤/Ulcer | `max drawdown`、`sqrt(mean(dd^2))` | 无 | 与波动相关但尾部不同 |
| 趋势 R²/效率系数 | 滚动回归 `R²`；`ER=|C_t-C_{t-n}|/sum|ΔC|` | 无趋势质量 | 与 MA 斜率相关 |

### P1：经典但可能冗余/数据受限

- Aroon、Vortex、PSAR、Ichimoku、SuperTrend、Keltner、%B；
- TRIX、CMO、TSI、Ultimate Oscillator、Awesome Oscillator、KST、StochRSI；
- Force Index、EOM、KVO、PVT、NVI/PVI、RVOL、VWAP 偏离、量能 RSI/量能震荡；
- 偏度/峰度、Parkinson/Garman–Klass、beta/特质波动、Hurst/熵/方差比；
- 跳空/隔夜/收盘位置/区间扩张。

### P2：不建议先做

- K 线形态（板块指数聚合后形态含义弱，且数量多、易过拟合）；
- Hilbert/周期/奇异指标；
- 同一指标的多窗口全排列（RSI6/12/24/48/60 全上）——先选一个代表，避免因子动物园。

## 5. 重要限制

1. **遗漏 ≠ 有增量**。RSI/KDJ/CCI/WR 很大程度上是同一价格位置变换；MFI/CMF/OBV 同源；Aroon/Donchian/52 周高点同源。
2. **当前 2026 OOS 已多次使用**；直接在这上面筛新因子会把选择偏差再叠加一层。下一轮必须用未参与选择的样本/前瞻窗口，或至少预先登记小因子块并做 BH。
3. **板块级数据限制**：只有 OHLCV、amount、涨跌家数；没有个股换手率/流通股本、盘口、逐笔、期货持仓。Amihud/换手率/买卖价差只能做近似或不做。
4. **当前结论是等权组合失败**，不等于单因子无效；新增因子应先做单因子增量检验，再做组合，不要直接再拟合权重。
5. 198 个经典因子是“候选池”，不是“应上池”；需要按相关性/覆盖率/稳定性去重。

## 6. 建议的下一步

先做一个小而独立的 **P0 经典技术块**，而不是扩 198：

```text
RSI14, KDJ_J9, CCI20, MFI14, CMF20,
DMI(+DI−-DI), Aroon_osc25, Donchian_pos20/60,
52w_high_proximity, realized_vol20, downside_vol20,
max_drawdown60, ulcer20, trend_r2_20, efficiency_ratio20
```

流程：

1. 计算这些因子在板块日截面上的覆盖率/相关性；
2. 与现有 47 因子做 rank 相关，去掉 `|ρ|>0.85` 的重复项；
3. 单因子在同一冻结协议下跑 OOS，BH 一个家族；
4. 只有单因子有增量，才做小组合；
5. 不在 2026 OOS 上继续挖；改用新鲜样本/前瞻窗口。

**先做缺口审计，不直接改生产。**
