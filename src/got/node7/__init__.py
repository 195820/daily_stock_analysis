# -*- coding: utf-8 -*-
"""GOT Phase 2（Node 7）精简风控执行壳。

五步流水线：
1. ``adapter.Phase2InputAdapter`` — 只读提取 Phase 1 的五项隔离输入；
2. ``risk.build_risk_plan`` — 账户总控、回撤缩放、体制硬止损、个股/板块硬上限；
3. ``holdings_review.review_holdings`` — 100% 确定性持仓处置 + thesis 四态 + 局部 LLM 复核影子；
4. ``selector.select_candidates`` — PIT 板块成分内纯本地粗选容量中军；
5. ``allocator.allocate`` — 等权整手配仓与最小下游兼容投影。

本包不直接读取 Node 1–5 原始字段（全部经 adapter）；不改变 Phase 1 算法。
"""
