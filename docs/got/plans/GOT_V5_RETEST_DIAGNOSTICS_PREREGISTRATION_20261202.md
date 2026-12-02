# GOT v5 Stage 1 诊断预注册（EW 反超 + 折间不稳定，2026-12-02）

> 输入：`data/_replay/v5_retest_stage1.json`（435 测试日 / 555 有效日 / 6 fold）+ 新数据底座。
> 目的：在不改模型、不做特征搜索的前提下，解释“模型输给 EW”与“fold 符号不稳”的死因。
> **预测值未随 Stage 1 JSON 落盘**，因此本诊断用**同一冻结折、同一特征、同一 GBDT 超参与 seed（42）**做一次确定性 replay 来物化每日预测分；不调参、不改折、不换标签。报告中必须登记此限制。

## 1. Decile 单调性与 Alpha 拆解

- 每个测试日、每个流动性门槛（主 ≥1e8，次 ≥2e8），候选池 = 该日 eligible 且 `amt20≥门槛` 且 U5 有限；按 M1 预测分降序切 10 个等数量桶（D10 最高；同分按 code 定序）。
- 每日桶值 = 桶内 U5 均值；EW = 全候选池 U5 均值。
- 指标：年化 U5 均值（mean×252）、年化波动（std×√252）、Sharpe（mean/std×√252）、D10−EW 日均差、IR（mean(diff)/std(diff)×√252）、全截面 RankIC（每日 Spearman(pred,U5)，报均值与 IC IR）。
- 次口径：`raw_excess = U5 × vol20 × √5`，仅报 D10 与 EW 的年化均值，避免 U5 口径误解。
- 判定（描述性，不强制单一结论）：
  - D10 年化 U5 < EW，或 D10 落在 D5–D8 之下 → 头部反转/特征负向；
  - D10 明显高于 EW 但 Sharpe/IR 输 → 纯波动/集中度；
  - RankIC 均值≈0 → 纯 OHLCV 在 5 日窗口无截面 Alpha。

## 2. 入选池污染与风格体检

- M1 每测试日 Top30（≥1e8）入选股：ST 占比（当前名称）；上市不足 **60 个交易日**（该股自身首根 bar 起算）的新股占比；入选股 vs EW 候选池的平均 `vol20`、平均 `amt20` 倍数。
- 剔除 ST + 新股后，在剩余候选中重新按 M1 预测分取 Top30，重算 Sharpe/MDD；EW 同步剔除后重算。对比剔除前后，判断污染是否为 EW 反超主因。
- 判定：若剔除后仍大幅输 EW → 污染不是主因；若显著收敛 → 新股/ST 是直接线索（但不下因果结论）。

## 3. 持仓宽度与波动率加权

- 固定 M1 预测分与候选池（≥1e8）：Top-50 / Top-100 / Top-200 等权；以及 Top30 内 `w_i ∝ 1/vol20` 归一化加权。
- 指标：年化 U5、Sharpe、MDD；与 EW、Top30 对比。
- 判定：扩宽或降波加权后仍大幅跑输 EW → 排除“只是持仓太集中”。

## 4. 6 折时间区间与市场状态

- 列出 6 折精确起止日期、测试日数；每折 M0/M1/EW 的日均 U5、年化 U5、年化波动、Sharpe、MDD、M1−M0。
- 同折市场状态：000905 收盘到收盘 fold 收益、fold 内日收益波动；面板 `regime` 的 bull 日占比。
- 判定：标注 M1 赢折/输折，检查是否与单边上涨/缩量轮动等状态对应；仅描述，不做状态择时结论。

## 5. 产物与纪律

- 脚本：`scripts/audit_v5_retest_diagnostics.py`；JSON：`data/_replay/v5_retest_diagnostics.json`；报告：`docs/got/plans/GOT_V5_RETEST_DIAGNOSTICS_20261202.md`。
- 复用 `scripts/audit_v5_retest_stage1.py` 的 `build_rows` / `build_board_context` / `_sharpe` / `_mdd` / 常量；不修改已提交的 Stage 1 脚本。`vol20`/上市天数/ST 可从个股缓存按 code+date 补算，或在本地扩展行构建（不改原脚本）。
- 零 LLM、零网络、零生产写入；报告必须写明“prediction replay”限制与所有口径。
