# -*- coding: utf-8 -*-
"""Node 3 v2.0：零 LLM 资金流向与多主体博弈观测引擎。

模块布局：
- ``flow_base``：Layer 1 成交份额迁移 / 板块内部结构 + 迁移摘要 + 跨日归档读取；
- ``position_game``：Layer 2 多主体博弈矩阵；
- ``netflow``：Layer 3 板块资金流净额；
- ``state_machine``：三层收敛为资本相位、语义卡与持仓告警。

包本身不导入子模块，避免部分安装/分阶段落地时循环或缺失依赖。
"""
