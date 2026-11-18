# GOT Node 2 组合搜索阶梯 Stage 0：并集可行性预注册（2026-11-17）

> 性质：**只读离线探针，零拟合**。本文件先于任何 Stage 0 读数运行冻结；运行后只回填
> 读数与判定，不改因子集合、不改 top-K、不改方向、不改窗口、不改阈值、不改聚类阈值。
>
> 前置：6e 已完成 52 因子 × 5 horizon 的单因子探针（`0/260` 过闸）。单因子 null
> 不等于组合 null；但全子集 \(2^{52}\) 不可穷举，两两组合 1,326×5 会击穿 FDR 与
> 有效样本量。Stage 0 先回答一个更便宜的问题：**52 个 top30 的并集，是否在容量日
> 覆盖了足够多的 abs_N population，使 80% 召回在数学上仍有可能？**

## 1. 数据与窗口

- 数据：`data/_replay/board_ohlcv_cache.json`（358 板 × 581 交易日，
  2024-06-18 ~ 2026-11-09；字段 `open/high/low/close/volume/amount/up_count/down_count`）。
- 每板按自己的日期索引取值；禁止全局索引切短史板块。
- `train` = 归档日 `2026-08-01~2026-11-14` ∩ 缓存日历；
  `oos` = 缓存日历 `2024-06-18~2026-07-31`；`all` = 两段并集。
- 因子只用 `<= t` 的数据；前向收益 = `T+1 open → T+N close`；两者不重叠。
- 缺失值不填补：窗口不足或任一输入为 NaN → 该板该日该因子缺失，不参与当日截面。

## 2. 因子与 top30（冻结）

- 52 个因子：`scripts/audit_node2_factor_ceiling.py:FACTOR_SPECS`（41）+
  `scripts/audit_node2_b_residual.py:RESIDUAL_SPECS`（11）；键、方向、公式完全复用，
  不新增/不重定义。
- 每个因子、每个 N、每日：有效板做截面 average-rank 百分位 → 按预注册方向调整 →
  取前 `K=30`（不足 30 全取；并列按 code 升序）。
- **并集** \(U_t(N)=\bigcup_{f\in 52}\mathrm{top30}_{f,t}\)。注意 \(U_t\) 不是可执行
  短名单；它只是 52 个独立 top30 的可行性上界，最多 52×30 个槽位。

## 3. 标签与主读数（冻结）

- N 网格：`{5,10,15,20,40}`；`θ_N = round(0.08 × sqrt(N/5), 4)`。
- 主标签 `abs_N`：`T+1 open → T+N close` 收益 `>= θ_N`。
- 容量口径：当日有有效前向收益的板中，`pop = |abs_N|`；仅 `1 ≤ pop ≤ K=30`
  的日子计入召回。`pop=0` 与 `pop>30` 登记但不进召回。
- 主读数：容量日
  `recall_union_t = |U_t ∩ abs_N_t| / pop_t`；
  日等权，主判窗口为 **OOS**；`train`/`all` 只作描述。
- 置信区间：`block_bootstrap_stats`，`block_len=N`，`n_bootstrap=2000`，
  固定 `seed=42`；只报 CI，不设额外显著性闸门。
- **Stage 0 判定（按 horizon 独立）**：
  - OOS `recall_union` 均值 `>= 80%` → 该 N 可进入 6f.1；
  - OOS `< 80%` → 该 N 停止组合搜索；
  - 若所有 N 均 `< 80%` → 停止整个组合阶梯，结论限定为「52 因子 top30 并集在
    容量日无法覆盖 80% population」，转 80%/K/N 重谈或成分股回补。
- 并集是上界，**Stage 0 通过不等于组合可实现 80%**；6f.1 仍须过预注册闸门。
- 不做 BH/FDR：Stage 0 不是 52 个因子的假设检验，而是单一可行性上界；不据此
  挑因子、不调 K、不改符号。

## 4. 辅助读数（不设闸门）

### 4.1 并集规模

- 每个 N、每个容量日：`|U_t|`、`|U_t|/universe_t`、`pop_t`；报中位数、p90、最大值。
- 另报容量日占扫描日比例、零 population 日、溢出日；与 6e 同口径。

### 4.2 top30 两两 Jaccard

- 对每个日、每对因子 `(f_i,f_j)`，若两个 top30 均非空：
  `J_ij(t)=|A_i∩A_j|/|A_i∪A_j|`。
- 日读数 = 该日所有有效因子对的 Jaccard 均值；报 OOS/all 的均值、中位数、p10/p90。
- 同时输出跨日均值最高的 10 对因子（要求 pair-days ≥100），用于诊断重复暴露；
  不据此删因子。

### 4.3 因子 rank 相关聚类与有效独立因子数

- 输入分数：每个因子的**方向调整后截面百分位**（与 top30 排序同源）。
- 每个日、每对因子：取两边都有有效分数的共同板；若共同板 `< 20` 则跳过；
  计算两个百分位向量的 Pearson 相关。该量是 rank-based 相关（百分位由 average-rank
  生成），预注册不再改用原始值 Spearman。
- 跨日聚合：对每对因子取有效日的算术均值；有效日 `< 100` 的 pair 记为缺失（0）。
- 聚类：距离 `d_ij = 1 - |corr_ij|`；`AgglomerativeClustering`，average linkage，
  `distance_threshold=0.30`（即 `|corr| >= 0.70` 视为同簇），不预设簇数。
- **有效独立因子数** = 簇数；另报相关矩阵正特征值的 participation ratio
  `(Σλ)^2 / Σλ²`（λ 截断负值为 0）。两者都只作描述，不作为 Stage 0 判定条件。
- 输出相关矩阵（52×52）与每簇成员，供 6f.1 块定义参考；不据此改块。

## 5. 停止规则与边界

- 仅当某 N 的 OOS 并集召回 `>=80%` 才允许进入 6f.1；不跳级、不做事后挑 N。
- Stage 0 不改生产 `STRENGTH_WEIGHTS`、不调 `PRE_RANK_K`、不进 shadow/生产、
  不写 `verification.md` 的生产读数（Stage 0 报告单独登记）。
- 未测：隔夜/日内分解、跨板 lead-lag、相位/年龄条件化；这些属于 6f.4 独立预注册，
  不得用 Stage 0 的 null 或通过结果替代。
- 若 Stage 0 通过但 6f.1 无块过闸，结论只限定为「52 因子线性组合无可提取召回增益」，
  不泛化为「所有模型/所有信息 null」。

## 6. 产物与复现

- 脚本：`scripts/audit_node2_combination_ladder.py --stage union`
- 读数：`data/_replay/node2_combination_union.json`（`/data/` 忽略，不入库）
- 报告：`docs/got/plans/GOT_NODE2_COMBINATION_UNION_REPORT_20261117.md`
- 单测：`tests/test_node2_combination_ladder.py`（并集召回/空集/Jaccard/
  聚类有效数/80% 判定）
- 复现：
  ```bash
  python scripts/audit_node2_combination_ladder.py --stage union \
      --json data/_replay/node2_combination_union.json
  ```
  冒烟：`--max-days 5`（只验管线，不作读数）。
- 运行前代码锚点：`b996be7`（2026-11-17）；运行后报告记录 `generated_at` 与结果摘要。
