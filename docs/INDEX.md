# 文档中心

> 2026-12-15 文档清理：当前有效文档按场景索引；旧版失效架构与历史过程稿不再披露，归档只保留索引（[`got/archive/README.md`](got/archive/README.md)、[`archive/plans/README.md`](archive/plans/README.md)）。

这里是项目文档入口。README 负责项目概览和快速开始；更完整的配置、部署、功能说明和排障内容从这里进入。

## 按场景选择

| 我想要 | 先看 | 继续看 |
| --- | --- | --- |
| 快速了解项目能做什么 | [README](../README.md) | [完整配置与部署指南](guide/full-guide.md) |
| 第一次把项目跑起来 | [小白客户端安装与配置](guide/beginner-client-setup.md) | [完整配置与部署指南](guide/full-guide.md) |
| 配置大模型渠道 | [LLM 配置指南](guide/LLM_CONFIG_GUIDE.md) | [LLM 服务商配置指南](guide/llm-providers.md) |
| 配置推送通知 | [通知能力基线](guide/notifications.md) | [完整配置与部署指南](guide/full-guide.md) |
| 部署到服务器或云平台 | [部署指南](guide/DEPLOY.md) | [云端 WebUI 部署](guide/deploy-webui-cloud.md)、[Zeabur 部署](docker/zeabur-deployment.md) |
| 使用 Bot / IM 接入 | [Bot 命令与接入](guide/bot-command.md) | [Bot 平台配置](bot/) |
| 排查运行问题 | [FAQ](guide/FAQ.md) | [诊断可靠性](guide/run-diagnostics-p0.md)、[更新日志](CHANGELOG.md) |
| 了解 GOT 决策系统现状 | [GOT 架构现状](got/architecture.md) | [GOT 文档导航](got/README.md) |
| 查看 GOT 待办与验证 | [GOT 待实施清单](got/backlog.md) | [GOT 待验证/影子期清单](got/verification.md) |
| 参与开发或提交 PR | [贡献指南](CONTRIBUTING.md) | [开发规则 AGENTS.md](AGENTS.md)、[API 规格](architecture/api_spec.json) |

---

## 一区 · 项目基底（`guide/`）

### 快速开始与总览

| 文档 | 内容 |
| --- | --- |
| [README](../README.md) | 项目定位、核心能力、快速开始、推送效果 |
| [小白客户端安装与配置](guide/beginner-client-setup.md) | 面向不会代码用户的客户端下载、模型配置、新闻源配置和常见问题 |
| [完整配置与部署指南](guide/full-guide.md) | 环境准备、运行方式、配置说明、部署路径和常见问题 |
| [FAQ](guide/FAQ.md) | 常见配置、模型、通知、部署和运行问题 |
| [更新日志](CHANGELOG.md) | 版本变化、能力调整和迁移说明 |

### 配置

| 文档 | 内容 |
| --- | --- |
| [LLM 配置指南](guide/LLM_CONFIG_GUIDE.md) | 大模型渠道、三层配置、Web 设置页和常见模型配置 |
| [LLM 服务商配置指南](guide/llm-providers.md) | Provider 预设、Actions 映射、错误分类和诊断建议 |
| [LiteLLM YAML 示例](examples/litellm_config.example.yaml) | LiteLLM 多渠道配置示例 |
| [通知能力基线](guide/notifications.md) | 企业微信、飞书、Telegram、Discord、Slack、邮件等通知渠道配置 |
| [Tushare 股票列表指南](guide/TUSHARE_STOCK_LIST_GUIDE.md) | Tushare 股票列表相关配置和使用说明 |
| [设置页帮助文案](guide/settings-help.md) | WebUI 设置页关键说明（维护向） |

### 使用专题

| 文档 | 内容 |
| --- | --- |
| [Bot 命令与接入](guide/bot-command.md) | Bot 命令、Webhook、平台接入和回调说明 |
| [Bot 平台配置](bot/) | 飞书、钉钉、Discord 等 Bot 配置截图和补充说明 |
| [ntfy 双向通道](bot/ntfy-channel.md) | ntfy 接入、4096 B/附件等硬限额、回声防护、多项目复用与排错对照表 |
| [实时告警中心](guide/alerts.md) | EventMonitor 基线、Web 规则管理、通知结果、冷却状态和边界 |
| [分析上下文包](guide/analysis-context-pack.md) | AnalysisContextPack 契约、运行态消费与可见性 |
| [诊断可靠性](guide/run-diagnostics-p0.md) | 运行诊断链路（P0 / P1 / P2 / P3） |
| [图片识别 Prompt](guide/image-extract-prompt.md) | 图片识别股票信息的 Prompt 与使用边界 |
| [OpenClaw Skill 集成](guide/openclaw-skill-integration.md) | OpenClaw / Skill 外部集成说明 |
| [AlphaSift 选股集成](guide/alphasift-integration.md) | AlphaSift Hotspot 契约边界与兼容回退路径 |

### 部署与打包

| 文档 | 内容 |
| --- | --- |
| [部署指南](guide/DEPLOY.md) | 服务器部署、Docker、systemd、Supervisor 等部署方式 |
| [云端 WebUI 部署](guide/deploy-webui-cloud.md) | 云服务器访问 WebUI 的部署说明 |
| [Zeabur 部署](docker/zeabur-deployment.md) | Zeabur 平台部署说明 |
| [桌面端打包说明](guide/desktop-package.md) | Electron 桌面端和 Web 构建产物打包说明 |

### 参考与开发

| 文档 | 内容 |
| --- | --- |
| [API 规格](architecture/api_spec.json) | FastAPI OpenAPI 规格产物 |
| [贡献指南](CONTRIBUTING.md) | Issue、PR、测试、文档同步和协作要求 |
| [开发规则 AGENTS.md](AGENTS.md) | 编码、测试、文档治理、GOT 运行规范（唯一权威；根 `CLAUDE.md` 为兼容入口） |

### 多语言

| 文档 | 内容 |
| --- | --- |
| [英文文档索引](INDEX_EN.md) | English documentation index |
| [英文 README](guide/README_EN.md) | English project overview and quick start |
| [繁中 README](guide/README_CHT.md) | 繁體中文項目概覽與快速開始 |

---

## 二区 · GOT 现行（`got/`）

| 文档 | 性质 |
| --- | --- |
| [got/README.md](got/README.md) | GOT 文档导航 |
| [got/architecture.md](got/architecture.md) | 当前架构权威描述（Node 1–7、数据供给、归档、开关） |
| [got/backlog.md](got/backlog.md) | 当前待实施事项 |
| [got/verification.md](got/verification.md) | 当前待验证/影子期清单与 2026-12-10 基线 |
| [got/RESEARCH_REDLINES_AND_ASSETS.md](got/RESEARCH_REDLINES_AND_ASSETS.md) | 研究红线与保留资产 |

### 现行实施计划（`got/plans/`）

| 计划 | 内容 |
| --- | --- |
| [GOT_NODE2_V2_UNBLOCKED_20261207.md](got/plans/GOT_NODE2_V2_UNBLOCKED_20261207.md) | Node 2 Ind-1+Con-A2 定稿与本地接入 |
| [GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md](got/plans/GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md) | Node 2 全量供数 + Node 6 防御/唤醒中枢 |
| [GOT_NODE3_V2_0_20261208.md](got/plans/GOT_NODE3_V2_0_20261208.md) | Node 3 v2.0 资金博弈观测引擎 |
| [GOT_NODE4_V2_0_20261208.md](got/plans/GOT_NODE4_V2_0_20261208.md) | Node 4 v2.0 事实催化与潜伏事件引擎 |
| [GOT_NODE4_V3_0_20261222.md](got/plans/GOT_NODE4_V3_0_20261222.md) | Node 4 v3.0 三轨 + 一锚事件驱动情报引擎（已实施，默认关闭） |
| [GOT_NODE6_V2_0_20261208.md](got/plans/GOT_NODE6_V2_0_20261208.md) | Node 6 v2.0（v5_defensive 唯一核心） |
| [GOT_PHASE1_SMOKE_30_20261209.md](got/plans/GOT_PHASE1_SMOKE_30_20261209.md) | Phase 1 smoke 修复与账本回填 |
| [GOT_PHASE2_NODE7_V2_0_20261209.md](got/plans/GOT_PHASE2_NODE7_V2_0_20261209.md) | Phase 2 Node 7 v2.0 精简执行壳 |
| [GOT_D2_30M_CROWDED_DIVERGENCE_20261210.md](got/plans/GOT_D2_30M_CROWDED_DIVERGENCE_20261210.md) | D2 30m 增量管道 |
| [node6_v2_local_runner.md](got/plans/node6_v2_local_runner.md) | 本地每日 runner |
| [GOT_RUN_REVIEW_20261217.md](got/plans/GOT_RUN_REVIEW_20261217.md) | 2026-12-17 运行复盘与 P0/P1/P2 改进实施基线 |
| [GOT_PREREG_STRATEGY_20261217.md](got/plans/GOT_PREREG_STRATEGY_20261217.md) | 待批准：Node 7 策略与「核心 vs 延伸」正交归因预注册（冻结） |

---

## 三区 · 归档索引（仅索引）

| 索引 | 说明 |
| --- | --- |
| [got/archive/README.md](got/archive/README.md) | GOT 历史归档分类索引；旧架构/过程稿正文已移除 |
| [archive/plans/README.md](archive/plans/README.md) | 非 GOT 旧计划分类索引；历史正文已移除 |
