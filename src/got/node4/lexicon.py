# -*- coding: utf-8 -*-
"""Node 4 v2.0：事件定性、方向判定与轻量板块提及（零 LLM / 零网络）。

本模块只输出**受控枚举**与**314 词表内的板块引用**：
- ``BUCKET_KEYS``：四桶（宏观政策 / 供给冲击 / 业绩突破 / 重大利空）；
- ``classify_event_bucket``：标题+摘要+事件类型 → 单桶；
- ``detect_direction``：文本方向（positive / negative / neutral）；
- ``extract_board_mentions``：文本中命中的 314 板块规范名/别名，按出现位置排序；
- 供给侧与公告触发词表，供账本挂载与结构化公告解析复用。

词表外名称一律不返回；本模块不产生新板块身份。
"""

from __future__ import annotations

from typing import Iterable, Optional

from src.got.node4.vocabulary import BoardVocabulary

BUCKET_KEYS: tuple[str, ...] = (
    "macro_policy",
    "supply_shock",
    "earnings_breakthrough",
    "negative_risk",
)

# 各桶标题关键词（声明序即匹配优先级：利空 > 供给 > 宏观 > 业绩）。
_NEGATIVE_RISK_KEYWORDS: tuple[str, ...] = (
    "减持", "拟减持", "大股东减持", "立案", "立案调查", "问询函", "关注函", "监管函",
    "行政处罚", "罚款", "预亏", "预减", "业绩下滑", "净利润下降", "下调评级", "下修",
    "退市风险", "终止上市", "停牌", "爆仓", "违约", "破产", "召回", "诉讼", "仲裁",
    "违规", "造假", "利空", "暴跌", "跌停", "低于预期", "不及预期", "大额解禁", "解禁",
)

_SUPPLY_SHOCK_KEYWORDS: tuple[str, ...] = (
    "停产", "减产", "限产", "涨价", "提价", "短缺", "紧缺", "断供", "供给收缩", "供给",
    "干旱", "洪涝", "台风", "暴雨", "地震", "海啸", "厄尔尼诺", "拉尼娜", "极端天气",
    "出口管制", "反倾销", "事故", "爆炸", "起火", "运输中断", "港口拥堵", "罢工", "产能",
)

_MACRO_POLICY_KEYWORDS: tuple[str, ...] = (
    "央行", "国务院", "政治局", "发改委", "财政部", "证监会", "货币政策", "财政政策",
    "降准", "降息", "加息", "汇率", "美联储", "欧洲央行", "规划", "补贴", "专项债",
    "国债", "减税", "降费", "峰会", "OPEC", "政策", "会议", "印发", "意见", "条例",
    "监管新规",
)

_EARNINGS_BREAKTHROUGH_KEYWORDS: tuple[str, ...] = (
    "中标", "订单", "合同", "预增", "预盈", "净利润增长", "业绩增长", "突破", "量产",
    "商业化", "获批", "签约", "扩产", "投产", "首发", "专利", "技术突破", "合作",
    "收购", "并购", "回购", "增持", "股权激励", "上市申请",
)

# 事件类型兜底（LLM/采集层给出的 event_type）。
_EVENT_TYPE_BUCKET: dict[str, str] = {
    "policy": "macro_policy",
    "macro": "macro_policy",
    "global": "macro_policy",
    "industry": "earnings_breakthrough",
    "company": "earnings_breakthrough",
    "earnings": "earnings_breakthrough",
}

_POSITIVE_DIRECTION_WORDS: tuple[str, ...] = (
    "上涨", "大涨", "涨停", "增长", "预增", "预盈", "超预期", "突破", "中标", "签约",
    "获批", "涨价", "提价", "扩产", "投产", "量产", "回暖", "复苏", "利好", "创新高",
    "提升", "改善", "落地", "合作", "订单",
)

_NEGATIVE_DIRECTION_WORDS: tuple[str, ...] = (
    "下跌", "大跌", "跌停", "下滑", "下降", "预亏", "预减", "亏损", "减持", "立案",
    "问询", "处罚", "罚款", "退市", "停牌", "违约", "破产", "召回", "事故", "爆炸",
    "停产", "断供", "下调", "下修", "利空", "风险", "制裁", "关税", "中断",
    "不及预期", "低于预期", "裁员",
)

# 大宗商品/农产品 → 314 板块名关键词（按名称/别名子串匹配）。
COMMODITY_BOARD_KEYWORDS: dict[str, list[str]] = {
    "原油": ["石油", "油气", "油服"],
    "天然气": ["燃气", "油气", "天然气"],
    "煤炭": ["煤炭", "焦炭"],
    "焦煤": ["煤炭", "焦炭"],
    "螺纹钢": ["钢铁", "特钢"],
    "铁矿石": ["钢铁", "铁矿"],
    "铜": ["铜", "有色"],
    "铝": ["铝", "有色"],
    "锌": ["锌", "有色"],
    "镍": ["镍", "有色"],
    "黄金": ["黄金", "贵金属"],
    "白银": ["白银", "贵金属"],
    "锂": ["锂", "能源金属"],
    "碳酸锂": ["锂", "能源金属", "电池"],
    "多晶硅": ["光伏", "硅"],
    "尿素": ["化肥", "化工"],
    "磷肥": ["化肥", "磷化工"],
    "钾肥": ["化肥", "钾肥"],
    "纯碱": ["纯碱", "化工"],
    "甲醇": ["甲醇", "化工"],
    "PVC": ["PVC", "化工", "塑料"],
    "橡胶": ["橡胶", "轮胎"],
    "纸浆": ["造纸"],
    "白糖": ["糖", "农产品"],
    "大豆": ["农业", "种植", "粮油"],
    "玉米": ["农业", "种植"],
    "小麦": ["农业", "种植"],
    "棉花": ["纺织", "种植"],
    "生猪": ["养殖", "猪肉"],
    "豆粕": ["饲料", "农业"],
}

# 结构化公告事件类型 → 标题关键词（announcements.py 按声明序首个命中定性）。
ANNOUNCEMENT_EVENT_TYPES: dict[str, tuple[str, ...]] = {
    "major_reduction": ("减持", "拟减持", "大股东减持"),
    "earnings_downgrade": ("预亏", "预减", "业绩下滑", "净利润下降", "下修"),
    "earnings_upgrade": ("预增", "预盈", "业绩增长", "净利润增长", "上修"),
    "regulatory_inquiry": ("问询函", "关注函", "监管函"),
    "investigation": ("立案", "立案调查", "行政处罚"),
    "lockup_release": ("解禁", "限售股解禁"),
    "contract_award": ("中标", "签订合同", "重大合同", "订单"),
    "suspension_risk": ("停牌", "退市风险", "终止上市"),
    "buyback": ("回购", "股份回购"),
    "equity_incentive": ("股权激励", "员工持股"),
    "restructuring": ("重组", "并购", "收购"),
}


#: 宏观/大盘综述类标题关键词：综合稿件不归属单一板块，不作为板块证据/发酵簇输入。
_MACRO_DIGEST_TITLE_KEYWORDS: tuple[str, ...] = (
    "投资避雷针",
    "午评",
    "收评",
    "股市午报",
    "14点快评",
    "午报",
    "早盘",
    "盘前",
    "三大指数",
    "两市",
    "沪指",
    "深成指",
    "创业板指",
    "美股收评",
    "美股收盘",
    "美联储",
    "欧洲央行",
    "日本央行",
    "美国CPI",
    "美国PPI",
    "非农就业",
)

#: 问询函程序性回复/中介意见标题标记（与结构化公告解析口径一致）。
_PROCEDURAL_INQUIRY_MARKERS: tuple[str, ...] = (
    "回复",
    "核查意见",
    "法律意见",
    "评估报告",
    "评估事项",
    "财务事项的说明",
)


def _contains_any(text: str, keywords: Iterable[str]) -> bool:
    return any(keyword and keyword in text for keyword in keywords)


def is_macro_digest_title(title: str) -> bool:
    """标题级噪声判定：宏观/大盘综述稿或问询函程序性回复（纯文本，无 IO）。"""
    text = str(title or "")
    if not text:
        return False
    if _contains_any(text, _MACRO_DIGEST_TITLE_KEYWORDS):
        return True
    return "问询函" in text and _contains_any(text, _PROCEDURAL_INQUIRY_MARKERS)


def classify_event_bucket(title: str, summary: str = "", event_type: str = "") -> str:
    """规则定性：标题+摘要优先，事件类型兜底；始终返回 ``BUCKET_KEYS`` 之一。"""
    text = f"{title or ''} {summary or ''}"
    if _contains_any(text, _NEGATIVE_RISK_KEYWORDS):
        return "negative_risk"
    if _contains_any(text, _SUPPLY_SHOCK_KEYWORDS):
        return "supply_shock"
    if _contains_any(text, _MACRO_POLICY_KEYWORDS):
        return "macro_policy"
    if _contains_any(text, _EARNINGS_BREAKTHROUGH_KEYWORDS):
        return "earnings_breakthrough"
    return _EVENT_TYPE_BUCKET.get(str(event_type or "").strip().lower(), "earnings_breakthrough")


def detect_direction(text: str) -> str:
    """词频方向判定：负面词多 → negative；正面词多 → positive；否则 neutral。"""
    content = str(text or "")
    if not content:
        return "neutral"
    negative = sum(content.count(word) for word in _NEGATIVE_DIRECTION_WORDS if word)
    positive = sum(content.count(word) for word in _POSITIVE_DIRECTION_WORDS if word)
    if negative > positive:
        return "negative"
    if positive > negative:
        return "positive"
    return "neutral"


def extract_board_mentions(
    text: str,
    vocab: BoardVocabulary,
    max_boards: int = 4,
) -> list[tuple[str, str]]:
    """从文本中提取 314 板块提及（规范名/别名），按首次出现位置排序并去重。

    - 同一起点优先更长词（``煤炭开采`` 优先于 ``煤炭``）；
    - 已被更长命中覆盖的子串不再重复计入；
    - 最多返回 ``max_boards`` 个 ``(board_code, board_name)``。
    """
    content = str(text or "")
    if not content or not getattr(vocab, "entries", None) or max_boards <= 0:
        return []

    lowered = content.casefold()
    hits: list[tuple[int, int, str, str]] = []
    for entry in vocab.entries:
        terms = (entry.name, *entry.aliases)
        for term in terms:
            length = len(term)
            if length < 2:
                continue
            start = lowered.find(term.casefold())
            if start >= 0:
                hits.append((start, length, entry.code, entry.name))

    hits.sort(key=lambda hit: (hit[0], -hit[1], hit[2]))
    selected: list[tuple[int, int, str, str]] = []
    used_codes: set[str] = set()
    for start, length, code, name in hits:
        if len(selected) >= max_boards:
            break
        if code in used_codes:
            continue
        end = start + length
        if any(start >= s and end <= s + l for s, l, _, _ in selected):
            continue
        selected.append((start, length, code, name))
        used_codes.add(code)

    return [(code, name) for _, _, code, name in selected]


def announcement_event_type(title: str) -> Optional[str]:
    """按 ``ANNOUNCEMENT_EVENT_TYPES`` 声明序首个命中返回公告事件类型。"""
    content = str(title or "")
    if not content:
        return None
    for event_type, keywords in ANNOUNCEMENT_EVENT_TYPES.items():
        if _contains_any(content, keywords):
            return event_type
    return None


__all__ = [
    "ANNOUNCEMENT_EVENT_TYPES",
    "BUCKET_KEYS",
    "COMMODITY_BOARD_KEYWORDS",
    "announcement_event_type",
    "classify_event_bucket",
    "detect_direction",
    "extract_board_mentions",
    "is_macro_digest_title",
]
