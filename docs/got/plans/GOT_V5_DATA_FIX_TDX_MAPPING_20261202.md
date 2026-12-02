# GOT V5 数据修复：用通达信原生文件重建 880 板块成分（2026-12-02）

状态：已落地（脚本 + 产物 + 校验，零 LLM）
脚本：`scripts/build_tdx_board_constituents.py`
产物：`data/_replay/tdx_board_constituents.json`
校验：`data/_replay/v5_data_fix_tdx_mapping_validation.json`

## 1. 问题

Node 2 的 358 个 880xxx 板块一直靠「TDX 板块名 → 东财概念/行业 CSV」反投成分。按
`scripts/audit_node2_board_stock_dilution.mapping_coverage` 的现行口径：

| 指标 | 值 |
|---|---|
| 目标板块 | 358 |
| 严格命中（exact + manual alias） | **157（43.85%）** |
| 宽松命中（含 difflib 模糊） | 228（63.69%） |
| 唯一成分股 | 4032 |

行业板块（8803xx）几乎全部未命中——东财 CSV 里没有「煤炭开采 / 水力发电 / 电器连锁」这类
通达信三级行业名。本轮改走 TDX 自己的数据，用**代码键**而不是名称模糊匹配。

## 2. 数据来源（全部取自 TDX HQ 服务器）

本机无 TDX 安装，文件来自 HQ `7709` 端口：

| 文件 | 来源 | 字节 | 用途 |
|---|---|---|---|
| `tdxzs3.cfg` | `zhb.zip` | 32730 | 板块定义：`名称\|880代码\|类型\|子类型\|标志\|映射键`（1071 条，含 604 个 880xxx） |
| `tdxzs.cfg` | `zhb.zip` | 18272 | 同上旧版（604 条，仅 880xxx；本轮作为 tdxzs3 的校验/回退） |
| `tdxbk.cfg` | `zhb.zip` | 1451 | 板块「简称 ↔ 全称」别名（116 组） |
| `incon.dat` | `zhb.zip` | 67543 | `#TDXNHY` T 码表 145 条、`#TDXRSHY` X 码表 474 条 |
| `tdxstat2.cfg` | `zhb.zip` | 947233 | 个股→单一 880 板块直连字段（第 14 字段，494 个板块） |
| `tdxhy.cfg` | HQ 单文件 | 150690 | 个股 → T 码 + X 码（5671 股） |
| `block_gn.dat` | `get_block_info` | 757083 | 概念板块成分（269 板块 / 41448 行） |
| `block_zs.dat` | `get_block_info` | 329507 | 指数板块成分（110 / 11554） |
| `block_fg.dat` | `get_block_info` | 453279 | 风格板块成分（151 / 20581） |
| `block.dat` | `get_block_info` | 281686 | 上述三者的合集（98 板块，无独有板块名，仅作完整性校验） |

`block_*.dat` 必须用 `get_block_info_meta` 取 size，再按 `0x7530` 字节分块 `get_block_info`
拼接（`get_and_parse_block_info` 有分块 bug，只解析出 22/269 个板块）。原件缓存在
`data/_replay/_v5_tdx_parts/`（含 `_manifest.json` 记录每个文件的来源），`--refresh` 可强制重下。

## 3. 连接规则（每条都要求 TDX 文件字段佐证）

| 板块类型 | 判定 | 证据字段 |
|---|---|---|
| 行业（`tdxzs3` 类型 2，129 个） | `tdxhy` 的 T 码前缀 ⊆ 板块映射键 | `tdxzs3` 第 6 字段 + `tdxhy` T 码；板块名与 `incon.dat #TDXNHY` 同名项 **129/129 完全一致** |
| 细分行业（类型 12，1 个） | `tdxhy` 的 X 码前缀 ⊆ 板块映射键 | `tdxzs3` 第 6 字段 + `tdxhy` X 码；与 `#TDXRSHY` 同名一致 |
| 概念 / 风格（类型 4 / 5，209 个） | block 文件板块名与 `tdxzs3` 全称精确相等；否则经 `tdxbk` 简称↔全称后精确相等 | `block_*.dat` 板块名 + `tdxbk` 别名（如 `锂电池概念 → 锂电池`） |
| 附加来源 | `tdxstat2` 第 14 字段的个股直连 880 代码，取并集 | `tdxstat2` 字段本身（181 个板块记录到该来源） |
| 地域（类型 3，19 个） | 无来源 → 全部 unmapped，不猜 | 见 §6 |

成分过滤：仅保留 A 股（SH `600/601/603/605/688/689`，SZ `000/001/002/003/300/301`），
剔除 B 股、基金、指数、债券。每个板块在 JSON 里记录 `join`（模式 / 命中的 block 名 /
别名证据）与 `n_by_source`（各证据来源贡献的 A 股条数）。

## 4. 结果

| 指标 | 东财名称映射（旧） | TDX 原生（新） |
|---|---|---|
| 命中板块 | 157 / 358（43.85%） | **339 / 358（94.69%）** |
| 唯一成分股 | 4032 | **5215** |
| 板块-股票条目 | 9740 | 36161 |

分类型覆盖（`boards` 直接派生）：

| 类型 | 目标 | 命中 | 条目数 |
|---|---|---|---|
| 概念 concept | 206 | 206（100%） | 27623 |
| 行业 industry_t | 129 | 129（100%） | 7655 |
| 风格 style | 3 | 3（100%） | 749 |
| 细分行业 industry_x | 1 | 1（100%） | 134 |
| 地域 region | 19 | 0 | 0 |

连接方式分布：精确 block 名 177、`tdxbk` 别名 32、`tdxhy` 前缀 130（合计 339）。
东财能命中的 157 个板块全部被 TDX 覆盖（`em_only_boards = []`），另有 182 个板块是 TDX 独有。

## 5. 独立佐证：与东财同名板块的成分重合度

对 157 个东财也能命中的板块，比较 TDX 成分覆盖东财成分的比例：

- 中位数 **88.24%**，均值 84.39%，p10 65.12%（`em_comparison.em_overlap`）。
- 偏差最大的几个都是分类口径差异而非连接错误，例如「白酒」TDX 19 只全部落在东财 41 只内
  （TDX 只收纯白酒，东财含泛酒类）；「光伏」TDX 触 400 上限、东财 100 只。

## 6. 未映射板块（19 个，全部是地域板块）

`黑龙江 880201 / 甘肃板块 880204 / 辽宁板块 880205 / 青海板块 880206 / 北京板块 880207 /
陕西板块 880208 / 天津板块 880209 / 广西板块 880210 / 河南板块 880213 / 宁夏板块 880214 /
山东板块 880215 / 山西板块 880217 / 湖北板块 880219 / 福建板块 880220 / 江西板块 880222 /
贵州板块 880229 / 海南板块 880230 / 西藏板块 880231 / 内蒙板块 880232`

原因（`unmapped[].reason = region_membership_not_in_downloadable_tdx_files`）：

1. 4 个 block 文件共 530 个板块名，按 32 个省级关键词全量检索，只命中「上海自贸」「海南自贸」
   这类概念，没有任何省级地域板块；
2. `tdxhy.cfg` 只有 T 码（行业）与 X 码（细分行业），无地域字段；
3. `tdxstat2.cfg` 第 14 字段只给个股一个概念/风格/行业板块，494 个取值中没有一个地域板块代码；
4. `tdxzs3.cfg` 里地域板块的第 6 字段是 1..32 的序号，但服务器没有配套的「个股→序号」文件。

结论：地域成分属于 TDX 客户端本地/服务端未开放的数据，按「不臆造」原则记为 unmapped。
这 19 个板块占 358 的 5.3%，不影响 >=320 的验收门槛。

## 7. 健全性检查

最大 5 个板块：专精特新 449、机器人概念 417、人工智能 415、新能源车 414、化工 414。
最小 5 个板块：电器连锁 2、公路 3、石油贸易 4、林业 4、商品城 4——均为 A 股真实小行业。

已知限制：TDX block 文件单板块上限 400 只，22 个宽概念板块触顶（5G概念 / 光伏 / 锂电池 /
人工智能 …），`tdxstat2` 直连可补回少量（如锂电池 400→404、专精特新 400→449），但大板块尾部
仍可能被截断。行业板块走 `tdxhy` 前缀聚合，不受 400 限制（化工 414）。

一致性断言（本轮已跑）：所有成分码均为 A 股前缀、无重复码、`n == len(codes)`、每个板块
`join.mode ∈ {tdxhy_prefix, block_exact, block_alias}`、无 block 名被两个板块同时占用
（`alias_conflicts = {}`）、`tdxstat2` 与行业前缀无冲突（`tdxstat2_industry_conflicts = []`）。

## 8. 复现

```bash
PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe
$PY scripts/build_tdx_board_constituents.py                    # 复用 _v5_tdx_parts 缓存，约 5s
$PY scripts/build_tdx_board_constituents.py --refresh          # 重下全部 TDX 原件，约 15s
$PY scripts/build_tdx_board_constituents.py --no-em            # 跳过东财对照
```

退出码 0 = 两项验收全过（`mapped_boards >= 320` 且 `unique_stocks > 4800`）。

## 9. 验收

| 判据 | 结果 |
|---|---|
| `mapped_boards >= 320` | **True（339）** |
| `unique_stocks > 4800` | **True（5215）** |
| 无「仅名称模糊匹配、无 TDX 字段」的连接 | 是（join 仅 exact / tdxbk alias / tdxhy 前缀 / tdxstat2 直连） |
| 每个板块记录连接来源 | 是（`join` + `sources` + `n_by_source`） |
| 与东财映射对照 | 157 → 339（+182），唯一成分 4032 → 5215（+1183） |

## 10. 后续建议（不在本轮范围）

1. Node 2 消费侧切换：优先读 `tdx_board_constituents.json`，东财 CSV 降为兜底；地域板块保留
   现有 EM 名称映射或标 `unavailable`，避免静默归零。
2. 大板块 400 上限：如需完整成分，可在 Node 2 侧对触顶板块用「东财并集」补尾部；当前 JSON 可用
   `n >= 400` 且 `sources` 含 `block_*` 识别触顶板块（22 个，见校验 `sanity.boards_at_block_cap`）。
3. 地域板块若后续拿到 TDX 客户端 `T0002/hq_cache/block.dat` 一类本地文件，可复用本脚本的
   block 解析入口增量接入。
