"""Node 2 常量与共享纯函数（板块宇宙/家族词表/入口约束/波次判定）。"""

from __future__ import annotations

import logging
import os
from datetime import date
from src.got.family_keywords import FAMILY_KEYWORDS
from typing import Optional


logger = logging.getLogger(__name__)

# 波次存续域（node2.v2 词表 = lane_hint）：降温/衰竭仍属"在波中"
MAINLINE_FAMILY_STATES = {"mainline", "launch", "cooling", "exhausted"}

NON_MAINLINE_RESET_STATES = {"neutral", "ambush", "defensive"}

# 吸筹观察/近失阈值（**仅 diagnostics**，不参与候选资格、不路由）
# 0.30 = 吸筹观察显示下限；0.21 = 近失下限（旧 AMBUSH_NEAR_MISS_RATIO 0.7 口径）
ACCUMULATION_WATCH_FLOOR = 0.30
ACCUMULATION_NEAR_MISS_FLOOR = 0.21

WAVE_GAP_MIN_DAYS = 2          # 出框间隙 ≥2 交易日（按记录条数计，规避日历日跨周末误判）

WAVE_STRENGTH_DRAWDOWN = 10    # 隙期强度自波峰回撤 ≥10 分 → 判真洗盘再启动

CONCEPT_UNIVERSE: dict[str, dict[str, list[str]]] = {
    # === AI 上游：芯片/半导体 ===
    "ai_chip": {
        "semiconductor_equip": ["半导体设备", "光刻机", "刻蚀机"],
        "ai_chip": ["AI芯片", "GPU", "寒武纪"],
        "memory_chip": ["存储芯片", "HBM概念", "高带宽内存"],
        "auto_chip": ["汽车芯片", "MCU芯片", "车规芯片"],
        "semiconductor_pkg": ["先进封装", "Chiplet", "玻璃基板"],
        "eda_ip": ["EDA概念", "芯片概念", "半导体概念", "第三代半导体", "第四代半导体", "RISC-V", "国产芯片"],
        "power_semiconductor": ["IGBT概念", "碳化硅", "氮化镓"],
        "electronic_components": ["元件", "电子化学品", "被动元件概念"],
    },
    # === AI 基建：算力/网络/散热 ===
    "ai_infra": {
        "compute_power": ["算力", "算力租赁", "东数西算", "AI服务器"],
        "optical_module": ["光模块", "CPO概念", "光通信", "光纤概念"],
        "liquid_cooling": ["液冷概念", "液冷服务器"],
        "pcb_connector": ["PCB概念", "高速连接器", "铜缆高速连接", "数据中心"],
    },
    # === AI 模型/平台 ===
    "ai_model": {
        "llm": ["大模型", "AIGC概念", "多模态AI", "AI语料"],
        "ai_platform": ["人工智能", "AI应用", "AI智能体", "智算中心"],
        "digital_economy": ["数字经济", "数字孪生", "国资云"],
    },
    # === AI 终端应用 ===
    "ai_terminal": {
        "ai_phone_pc": ["AI手机", "AI PC", "AI眼镜", "AIPC概念"],
        "consumer_elec": ["消费电子", "混合现实", "OLED概念", "MiniLED", "柔性屏"],
        "apple_chain": ["苹果概念"],
        "new_content": ["短剧游戏", "谷子经济"],
    },
    # === 机器人 ===
    "robot": {
        "humanoid": ["人形机器人", "具身智能", "机器人概念"],
        "robot_parts": ["减速器", "丝杠", "传感器", "伺服", "控制器", "电机", "机器人执行器", "机器视觉"],
        "robot_system": ["机器人", "工业机器人", "服务机器人"],
    },
    # === 智能驾驶 ===
    "auto_drive": {
        "smart_drive": ["自动驾驶", "智能驾驶", "智能座舱", "车路云", "激光雷达"],
        "new_energy": ["新能源车", "固态电池", "充电桩", "高压快充", "换电概念"],
        "battery_tech": ["BC电池", "钙钛矿电", "TOPCon电", "钠电池", "麒麟电池", "刀片电池", "动力电池回收"],
        "auto_market": ["汽车整车"],
    },
    # === 新兴主题 ===
    "emerging": {
        "low_altitude": ["低空经济", "飞行汽车", "eVTOL", "无人机"],
        "data_element": ["数据要素"],
        "huawei_chain": ["华为概念", "鸿蒙概念", "华为海思", "华为手机", "华为算力", "华为欧拉"],
        "satellite": ["卫星互联网", "卫星导航", "北斗", "5G概念", "6G概念", "商业航天"],
        "frontier": ["可控核聚变"],
    },
    # === 科技防守 ===
    "tech_defensive": {
        "innovative_drug": ["创新药", "生物医药", "CXO概念", "医疗器械", "减肥药", "医美概念", "生物制品", "细胞免疫治疗", "中药"],
        "power_grid": ["电力", "特高压", "智能电网", "绿色电力", "虚拟电厂", "核电概念", "电网设备"],
        "energy_storage": ["储能", "光伏概念", "锂电池概念", "氢能源", "风电"],
    },
    # === 金融 ===
    "finance": {
        "securities": ["券商"],
        "insurance": ["保险"],
        "banking": ["银行"],
        "diversified_finance": ["多元金融", "信托"],
    },
    # === 外围联动 ===
    "external": {
        "nvidia": ["英伟达概念"],
    },
    # === 周期 ===
    "cyclical": {
        "nonferrous": ["有色金属", "铜", "黄金概念", "稀土永磁", "铝"],
        "steel_chem": ["钢铁", "化工", "化纤"],
        "new_materials": ["PEEK材料", "碳纤维概", "石墨烯", "超导概念", "有机硅概", "合成生物"],
    },
    # === 消费 ===
    "consumer": {
        "beverage": ["白酒", "白酒概念"],
        "healthcare_consumer": ["医美概念"],
        "travel": ["旅游", "旅游概念", "酒店餐饮"],
        "silver_economy": ["养老概念", "养老金持"],
        # A-2 (2026-10-11)：消费/周期/资源词补齐——
        # Node 4 事件提取 affected_sectors 与 T5/narrative 扇出此前只偏科技，
        # 周期/消费候选（煤炭/石油/乳业等）不在 concept_set → 事件静默丢弃。
        # 以下名称取自东财 sector_flow_all / TDX 候选实际命名，同步服务
        # catalyst_calendar 的 concept_set 闸门（macro_rule/T5/narrative 匹配）。
        "food_daily": ["乳业", "食品加工", "预制菜", "休闲食品", "调味品", "零售", "饮料制造"],
        "coal_oil": ["煤炭概念", "煤炭开采加工", "石油加工贸易", "焦炭"],
        "ports_transport": ["港口航运", "航运概念", "运输服务", "物流"],
        "utilities": ["水利", "电力"],
    },
    # === 周期（A-2 扩展） ===
    "cyclical_ext": {
        "metals": ["金属铜", "金属锌", "金属铅", "小金属", "能源金属", "工业金属", "贵金属"],
        "coal_steel_ext": ["煤炭", "焦炭", "特钢概念", "建筑材料", "装修装饰", "建筑装饰"],
        "chemicals": ["化学纤维", "化学制药", "化学制品", "染料"],
        "machinery": ["工程机械", "工业母机", "专用设备", "通用设备", "农机"],
        "oil_gas": ["石油加工", "油气开采", "油服工程", "油运"],
    },
    # === 金融/电信/传媒（A-2 扩展） ===
    "telecom_media": {
        "telecom": ["通信服务", "电信运营"],
        "media": ["文化传媒", "影视院线", "网络游戏", "互联网服务"],
        "auto_service": ["汽车服务及其他"],
        "misc": ["高铁", "综合"],
    },
    # === 军工 ===
    "military": {
        "aerospace": ["航天航空", "国防军工", "航空发动机", "卫星", "无人机", "军民融合"],
    },
}

_CATEGORY_GROUP: dict[str, str] = {
    # AI 上游
    "semiconductor_equip": "半导体设备",
    "ai_chip": "AI芯片",
    "memory_chip": "存储芯片",
    "auto_chip": "汽车芯片",
    "semiconductor_pkg": "先进封装",
    "eda_ip": "EDA/IP",
    "power_semiconductor": "功率半导体",
    "electronic_components": "元器件/材料",
    # AI 基建
    "compute_power": "算力",
    "optical_module": "光模块/CPO",
    "liquid_cooling": "液冷散热",
    "pcb_connector": "PCB/连接器",
    # AI 模型
    "llm": "大模型",
    "ai_platform": "AI平台",
    "digital_economy": "数字经济",
    # AI 终端
    "ai_phone_pc": "AI手机/PC",
    "consumer_elec": "消费电子",
    "apple_chain": "苹果产业链",
    "new_content": "新内容消费",
    # 机器人
    "humanoid": "人形机器人",
    "robot_parts": "机器人零部件",
    "robot_system": "机器人整机",
    # 智能驾驶
    "smart_drive": "智能驾驶",
    "new_energy": "新能源车",
    "battery_tech": "电池技术",
    "auto_market": "汽车整车",
    # 新兴主题
    "low_altitude": "低空经济",
    "data_element": "数据要素",
    "huawei_chain": "华为产业链",
    "satellite": "卫星/商业航天",
    "frontier": "前沿科技",
    # 科技防守
    "innovative_drug": "创新药",
    "power_grid": "电力",
    "energy_storage": "新能源",
    # 金融
    "securities": "券商",
    "insurance": "保险",
    "banking": "银行",
    "diversified_finance": "多元金融",
    # 外围联动
    "nvidia": "英伟达",
    # 周期
    "nonferrous": "有色",
    "steel_chem": "钢铁化工",
    "new_materials": "新材料",
    # 消费
    "beverage": "白酒",
    "healthcare_consumer": "医美",
    "travel": "旅游酒店",
    "silver_economy": "养老",
    # 消费/周期扩展（A-2）
    "food_daily": "食品零售",
    "coal_oil": "煤炭石油",
    "ports_transport": "港口运输",
    "utilities": "公用事业",
    "metals": "金属资源",
    "coal_steel_ext": "煤钢建材",
    "chemicals": "化工化纤",
    "machinery": "机械设备",
    "oil_gas": "油气油服",
    "telecom": "通信服务",
    "media": "文化传媒",
    "auto_service": "汽车服务",
    "misc": "综合/misc",
    # 军工
    "aerospace": "军工航天",
}

_ALL_KEYWORDS: list[str] = [
    kw
    for group in CONCEPT_UNIVERSE.values()
    for keywords in group.values()
    for kw in keywords
]

STRENGTH_WEIGHTS: dict[str, float] = {
    "price_momentum": 0.30,
    "turnover_expansion": 0.25,
    "relative_strength": 0.25,
    "breadth_health": 0.20,
}

# 四维强度因子顺序 = 输出契约（截面排名的维度；与 STRENGTH_WEIGHTS 键一致）
STRENGTH_FACTORS: tuple[str, ...] = tuple(STRENGTH_WEIGHTS)

# Node 6 短名单融合因子（消费契约冻结）：`strength_score` 已含 turnover_expansion，
# 此处不重复计权。换因子只改本常量，Node 6 `_pre_rank_features` 逻辑零改动。
# 2026-11-18 起默认主键改为 `ma60_bias`（审计键 c_ma60_bias），
# `GOT_NODE2_MA60_RANKING=0` 时回退本旧融合。
PRE_RANK_PRIMARY_FACTOR: str = "ma60_bias"
PRE_RANK_FACTORS: tuple[str, ...] = (
    "price_momentum",
    "breadth_health",
    "relative_strength",
)

_LIFECYCLE_ACTION_MAP: dict[str, str] = {
    "launch": "aggressive_buy",
    "acceleration": "buy",
    "mature": "reduce_or_hold",
    "late_stage": "exit_only",
    "mature_exhausted": "exit",
}

_POLICY_SUPPORTED_CHAINS = {"AI硬件", "AI软件", "新能源"}

_BOARD_FETCH_LIMIT = 500

_KEYWORD_MIN_COVERAGE = 0.3

_FRAME_GROUP: dict[str, str] = {
    # AI 全产业链
    "semiconductor_equip": "AI产业链", "ai_chip": "AI产业链",
    "memory_chip": "AI产业链", "auto_chip": "AI产业链",
    "semiconductor_pkg": "AI产业链", "eda_ip": "AI产业链",
    "power_semiconductor": "AI产业链", "electronic_components": "AI产业链",
    "compute_power": "AI产业链", "optical_module": "AI产业链",
    "liquid_cooling": "AI产业链", "pcb_connector": "AI产业链",
    "llm": "AI产业链", "ai_platform": "AI产业链", "digital_economy": "AI产业链",
    "ai_phone_pc": "AI产业链", "consumer_elec": "AI产业链",
    "apple_chain": "AI产业链", "new_content": "AI产业链",
    # 机器人
    "humanoid": "机器人", "robot_parts": "机器人", "robot_system": "机器人",
    # 智能驾驶
    "smart_drive": "智能驾驶", "new_energy": "智能驾驶", "battery_tech": "智能驾驶",
    "auto_market": "智能驾驶",
    # 新兴主题（各自独立）
    "low_altitude": "低空经济", "data_element": "数据要素",
    "huawei_chain": "华为系", "satellite": "卫星通信", "frontier": "前沿科技",
    # 科技防守
    "innovative_drug": "医药", "power_grid": "电力", "energy_storage": "新能源",
    # 金融
    "securities": "金融", "insurance": "金融", "banking": "金融",
    "diversified_finance": "金融",
    # 其他
    "nvidia": "外围联动",
    "nonferrous": "黄金/有色", "steel_chem": "钢铁化工", "new_materials": "新材料",
    "consumer": "消费", "beverage": "消费", "healthcare_consumer": "消费",
    "travel": "消费", "silver_economy": "消费",
    "aerospace": "军工",
}

_FRAME_GROUP_KEYWORDS: list[tuple[list[str], str]] = [
    # AI 全产业链（半导体上游优先匹配）
    (["芯片", "半导体", "光刻", "EDA", "封装", "HBM", "高带宽内存", "存储芯片", "GPU", "寒武纪", "RISC-V", "国产芯片",
      "元件", "电子化学品", "被动元件", "IGBT", "碳化硅", "氮化镓", "玻璃基板"], "AI产业链"),
    (["算力", "光模块", "CPO", "液冷", "PCB", "铜缆", "数据中心", "东数西算", "华为算力", "华为海思"], "AI产业链"),
    (["大模型", "AIGC", "多模态", "人工智能", "AI应用", "智能体", "智算", "AI语料",
      "数字经济", "数字孪生", "国资云"], "AI产业链"),
    (["AI手机", "AI PC", "AI眼镜", "AIPC", "消费电子", "混合现实", "OLED", "MiniLED", "折叠屏",
      "短剧游戏", "谷子经济"], "AI产业链"),
    (["苹果概念"], "AI产业链"),
    # 机器人
    (["人形机器人", "人形机器", "具身智能", "机器人", "减速器", "丝杠", "伺服", "机器人执行器", "机器视觉"], "机器人"),
    # 智能驾驶（必须在新能源/电力之前）
    (["自动驾驶", "智能驾驶", "智能座舱", "车路云", "激光雷达", "无人驾驶", "车联网", "高压快充", "换电"], "智能驾驶"),
    (["新能源车", "固态电池", "充电桩", "汽车整车"], "智能驾驶"),
    # 数据要素
    (["数据要素"], "数据要素"),
    # 华为系
    (["华为概念", "华为欧拉", "欧拉"], "华为系"),
    (["鸿蒙"], "华为系"),
    # 低空经济
    (["低空经济", "飞行汽车", "eVTOL", "无人机"], "低空经济"),
    # 卫星/通信
    (["卫星", "北斗", "5G", "6G", "商业航天", "航天航空", "国防军工"], "卫星通信"),
    # 前沿科技
    (["可控核聚变", "量子科技"], "前沿科技"),
    # 电池技术（新能源细分）
    (["BC电池", "钙钛矿电", "TOPCon电", "钠电池", "麒麟电池", "刀片电池", "动力电池回收"], "电池技术"),
    # 核电/绿电/电力
    (["核电", "核能"], "核电/绿电"),
    (["绿色电力", "绿电"], "核电/绿电"),
    # 新能源/储能
    (["储能", "光伏", "锂电池", "氢能", "风电"], "新能源"),
    # 电力（特高压/电网）
    (["电力", "特高压", "智能电网", "虚拟电厂"], "电力"),
    # 医药
    (["创新药", "生物医药", "CXO", "医疗器械", "医药", "减肥药", "医美概念"], "医药"),
    # 金融
    (["券商", "保险", "银行", "信托", "多元金融"], "金融"),
    # 黄金/有色
    (["黄金", "有色", "铜", "铝", "稀土", "锂矿"], "黄金/有色"),
    # 新材料
    (["PEEK", "碳纤维概", "石墨烯", "超导", "有机硅概", "合成生物"], "新材料"),
    # 钢铁化工
    (["钢铁", "化工", "化纤"], "钢铁化工"),
    # 军工
    (["军工", "航空", "船舶", "航运", "国防", "军民融合"], "军工"),
    # 消费
    (["白酒", "白酒概念", "食品", "家电", "旅游", "酒店", "零售", "养老概念", "养老金持", "宠物经济"], "消费"),
    # 外围
    (["英伟达"], "外围联动"),
]

_CONCURRENT_FETCHES = 5

_KLINE_LOOKBACK_DAYS = 90

_QUICK_TOP_N = 30

_LAUNCH_UNIVERSE_MIN = 50

_LAUNCH_MISSING_MAX_RATIO = 0.20

PHASE_FETCH_BUDGET = 120

_LIFECYCLE_CAL_LOOKBACK_DAYS = 400

_MAINLINE_ENTRY_MAX_DIST_DEFAULT = -0.02

def decide_wave_days(
    current_state: str,
    current_strength: float,
    today: date,
    prev_record,
    anchor_record,
    gap_records: list,
) -> tuple[int, Optional[date], float]:
    """波次判定核心（在线 _calc_wave_days 专用；回填脚本若补亦须复用本函数，决策 2）。

    语义：
    - 无前记录 / 今日经非主线族退出 → 重置 1（新波）
    - 前日非主线族 → 无条件重置 1（经 neutral/ambush/defensive 退出）
    - 降温期（今日 cooling/exhausted）→ 冻结继承（同波存续，天数不累加）
    - 前日 mainline/launch → +1，波峰滚动更新
    - cooling/exhausted → mainline/launch 回归 → 两段式回撤结构判定：
      间隙 <2 交易日（单日闪断/单日深 V）→ 冻结；
      隙期自出框前平台回撤 ≥10 分 → 真洗盘再启动，重置 1；否则冻结。
      回撤取隙期最低强度（非最高）：真实样本中 4 起真二波有 3 起隙期带反弹回升段，
      若取隙期最高强度，回升段会抵消回撤、漏判焦炭加工/煤炭开采/航运概念；
      判据只认回撤深度不认形态：复合铜箔（真二波，隙期 47→78 回升）与种植业 08-27（噪声，浅 V）
      均呈 V 形，V 形态无判别力；单日深 V 的"2 日确认"由后续交易日的回撤判定自然完成（读法 A）。
    - 冻结时波峰滚动更新（波峰仅作展示/埋点口径，不参与重置判定）。
    - 回撤基准 = 出框前平台强度（锚点日 strength，plan.md 口径），不用存储波峰（可能被旧逻辑污染）。
    - 间隙出现非主线族记录 → 视为已经退出过，无条件重置。
    - 冻结继承的 wave_days 兜底 ≥1（防御旧记录 wave_days 为 NULL）。

    Args:
        current_state:   当日车道（node2.v2 = `lane_hint`；v1 归档行为历史上是 `state` 字符串）
        current_strength: 当日强度分（0-100）
        today:           当日日期（交易日历）
        prev_record:     最近一条历史记录（< today），无前记录传 None；
                         需带 lane_hint（缺该列时回退 state）/wave_days/wave_start_date/
                         wave_peak_strength/tracking_date/strength_score
        anchor_record:   最近一条主线族历史记录（出框前平台锚点），无则 None；
                         仅当日回到 mainline/launch 且前日为 cooling/exhausted 时需要，其余场景可传 None
        gap_records:     anchor（不含）至今日（不含）之间的记录列表，可不排序（内部按日期升序）
    """
    strength = float(current_strength or 0)

    # 无前记录 → 新波起点；今日经非主线族退出 → 波终结重置（冷却位不存续）
    if prev_record is None or current_state not in MAINLINE_FAMILY_STATES:
        return 1, today, strength

    prev_state = getattr(prev_record, "lane_hint", None) or getattr(prev_record, "state", None)
    prev_wd = int(getattr(prev_record, "wave_days", 0) or 0)
    prev_start = getattr(prev_record, "wave_start_date", None) or prev_record.tracking_date
    prev_peak = float(getattr(prev_record, "wave_peak_strength", 0) or 0)

    # 前日非主线族（neutral/ambush/defensive）→ 波已终结，无条件重置；
    # state 为 None 的旧版本记录同样视为波间断（保守重置）
    if not prev_state or prev_state in NON_MAINLINE_RESET_STATES:
        return 1, today, strength

    # ── 今昨均在主线族 ──
    # 降温期（cooling/exhausted）：冻结继承，天数不累加；波峰照常滚动（仅展示口径，不参与重置判定）
    if current_state not in ("mainline", "launch"):
        return max(prev_wd, 1), prev_start, max(prev_peak, strength)

    # 前日主线族 → 当前波延续，波峰滚动更新
    if prev_state in ("mainline", "launch"):
        return prev_wd + 1, prev_start, max(prev_peak, strength)

    # ── cooling/exhausted → mainline/launch 回归：决策 2 回撤结构判定 ──
    if anchor_record is None:
        return 1, today, strength

    anc_wd = int(getattr(anchor_record, "wave_days", 0) or 0)
    anc_start = getattr(anchor_record, "wave_start_date", None) or anchor_record.tracking_date
    anc_peak = float(getattr(anchor_record, "wave_peak_strength", 0) or 0)
    # 出框前平台强度（锚点日强度，回撤基准；plan.md"低于出框前平台 ≥10 分"口径）
    anc_platform = float(getattr(anchor_record, "strength_score", 0) or 0)

    gaps = sorted(gap_records or [], key=lambda r: r.tracking_date)

    # 间隙中出现非主线族退出态 → 波已断过，无条件重置（结论 B）
    if any(
        (getattr(r, "lane_hint", None) or getattr(r, "state", None)) in NON_MAINLINE_RESET_STATES
        for r in gaps
    ):
        return 1, today, strength

    # 间隙按交易日计（记录条数）；单日闪断/单日深 V 不重置 → 冻结继承（锚点口径）
    if len(gaps) < WAVE_GAP_MIN_DAYS:
        return max(anc_wd, 1), anc_start, max(anc_peak, strength)

    # 回撤结构：隙期最低强度自出框前平台回撤 ≥10 分 → 真洗盘再启动，重置波次（复合铜箔型）；
    # 取最低而非最高：回升段不能抵消回撤（焦炭加工/煤炭开采/航运三起真二波均带隙期回升）；
    # 基准用锚点日平台强度而非存储波峰（波峰可能被旧逻辑污染）；
    # 不另设 V 形回升豁免（真实样本验证：V 形态对真二波/噪声无判别力）
    gap_strengths = [float(getattr(r, "strength_score", 0) or 0) for r in gaps]
    if anc_platform - min(gap_strengths) >= WAVE_STRENGTH_DRAWDOWN:
        return 1, today, strength

    # 回撤不足 → 同波延续，冻结继承（种业型：状态翻动但强度未回撤；种植业 08-27 型浅 V）
    return max(anc_wd, 1), anc_start, max(anc_peak, strength)

def _keyword_matches(board_name: str, keywords: list[str]) -> bool:
    """判断板名是否命中任一关键词。

    优先级：
    1. 精确匹配（name == kw）
    2. 前缀匹配（name 以 kw 开头）
    3. 子串匹配：仅当 kw 长度 ≥ 板名长度 × _KEYWORD_MIN_COVERAGE
    4. 括号别名匹配：板名括号内包含关键词（如"共封装光学(CPO)" 匹配 "CPO"）
    """
    import re
    # 提取括号内别名
    paren_aliases = re.findall(r'[（(](.*?)[）)]', board_name)

    for kw in keywords:
        if board_name == kw:
            return True
        if board_name.startswith(kw):
            return True
        if len(kw) >= len(board_name) * _KEYWORD_MIN_COVERAGE and kw in board_name:
            return True
        # 括号别名精确匹配
        if any(kw == alias for alias in paren_aliases):
            return True
    return False

def _build_frame_group(board_name: str) -> str:
    """根据板块名称动态归入主线家族（Node 2 v2：使用 FAMILY_KEYWORDS）。"""
    for family_name, keywords in FAMILY_KEYWORDS:
        if any(kw in board_name for kw in keywords):
            return family_name
    return "其他"

def get_mainline_entry_max_dist() -> Optional[float]:
    """`GOT_MAINLINE_ENTRY_MAX_DIST`：新入主线允许的最大距高（缺省 -0.02）。

    `-0.02` = 距 20 日高 2% 以内的板块不进主线输出；`off`/`none` 关闭。
    这是**入口质量约束**，不是收益预测：不猜涨跌，只拒绝追顶入场。
    """
    raw = (os.getenv("GOT_MAINLINE_ENTRY_MAX_DIST",
                     str(_MAINLINE_ENTRY_MAX_DIST_DEFAULT)) or "").strip().lower()
    if raw in ("off", "none", "disable", "disabled"):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _MAINLINE_ENTRY_MAX_DIST_DEFAULT
    return min(0.0, max(-1.0, value))

def _entry_distance(sector) -> Optional[float]:
    """板块距 20 日高的比例（负值 = 低于高点）；字段缺失返回 None（fail-open）。"""
    close = (sector.indicators or {}).get("pos_close")
    high = (sector.indicators or {}).get("pos_high20")
    if not close or not high or high <= 0:
        return None
    return close / high - 1.0

def get_launch_topn() -> int:
    """Deprecated compatibility shim：launch 已走主线，不再有 launch TopN。"""
    return 0

class Node2Constants:
    """Node 2 类级可调参数（6 维埋伏权重 + 取数缓存/时间线通道上限）。"""

    _constituent_cache: dict[str, tuple[date, dict]] = {}

    # 6 维埋伏权重（和 = 1.0）——仅生成特征分，不路由
    _AMBUSH_W_RS_RATIO = 0.20              # 截面相对强度低位
    _AMBUSH_W_RS_MOMENTUM = 0.15           # 动量转正
    _AMBUSH_W_TURNAROUND = 0.15            # 动量刚转正窗口
    _AMBUSH_W_ACCUMULATION = 0.25          # 结构吸筹（最高权重）
    _AMBUSH_W_VOLUME_POSITION = 0.15       # 量价位置（低位放量=吸筹）
    _AMBUSH_W_STRENGTH_CAP = 0.10          # 强度上限（越低=空间越大）
    _AMBUSH_COLDSTART_WARMUP_DAYS = 5

    # 时间线供给通道上限（防前日板块清单无界膨胀）
    _TIMELINE_SUPPLY_MAX = 50
