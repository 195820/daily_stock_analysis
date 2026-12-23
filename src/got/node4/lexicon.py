# -*- coding: utf-8 -*-
"""Node 4 v2.0：事件定性、方向判定与标题噪声过滤（零 LLM / 零网络）。

本模块只输出**受控枚举**与**过滤判定**：
- ``BUCKET_KEYS``：四桶（宏观政策 / 供给冲击 / 业绩突破 / 重大利空）；
- ``classify_event_bucket``：标题+摘要+事件类型 → 单桶；
- ``detect_direction``：文本方向（positive / negative / neutral）；
- ``is_macro_digest_title``：宏观/大盘综述稿与程序性问询回复判定；
- ``is_commodity_price_digest_title``：纯商品期货涨跌播报判定；
- 供给侧与公告触发词表，供账本挂载与结构化公告解析复用。

板块归属由全量标题 LLM 批扫完成；本模块不再做规则词表映射，也不产生新板块身份。
"""

from __future__ import annotations

from typing import Iterable, Optional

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
    "棕榈油": ["食品", "食用油", "油脂", "农产品"],
}

#: 隔夜 CLS 回溯保留词：海外科技龙头/宏观政策/灾害与供给冲击。
#: 规则仅用于回溯过滤，不改变正文与 buckets 归属判定。
_OVERNIGHT_IMPORTANT_KEYWORDS: tuple[str, ...] = (
    "openai", "gpt", "chatgpt", "anthropic", "claude", "nvidia", "英伟达",
    "google", "deepmind", "gemini", "meta", "llama", "microsoft", "微软",
    "techcrunch", "机器人", "灵巧操作", "具身智能", "人形机器人", "开源",
    "芯片", "半导体", "光刻", "hbm", "算力", "数据中心", "人工智能",
    "美联储", "欧洲央行", "日本央行", "降息", "加息", "利率", "通胀", "cpi",
    "非农", "关税", "制裁", "出口管制", "实体清单", "OPEC", "减产", "增产",
    "库存", "原油", "天然气", "黄金", "铜", "稀土", "锂",
    "地震", "台风", "暴雨", "洪涝", "干旱", "海啸", "火山", "罢工",
    "事故", "爆炸", "停产", "断供", "港口", "航运", "停航",
)

#: NoisePenalty 档位（用于 BurstScore 乘性降噪；常量在 lexicon 单一维护）。
NOISE_PENALTY_VALUES: dict[str, float] = {
    "normal": 1.0,
    "unsplittable_digest": 0.2,
    "limit_up_rerun": 0.2,
    "lhb_flow": 0.2,
    "institution_forecast": 0.3,
    "entertainment": 0.0,
}

_NOISE_LIMIT_UP_RERUN_TERMS: tuple[str, ...] = (
    "涨停复盘", "涨停分析", "涨停板复盘", "连板复盘", "涨幅榜",
)
_NOISE_LHB_TERMS: tuple[str, ...] = (
    "龙虎榜", "席位买入", "席位卖出", "营业部买入", "营业部卖出",
)
_NOISE_INSTITUTION_FORECAST_TERMS: tuple[str, ...] = (
    "机构预测", "机构预计", "机构看高", "目标价", "远期预测",
    "未来三年", "2028年", "2030年", "长期空间",
)
_NOISE_ENTERTAINMENT_TERMS: tuple[str, ...] = (
    "娱乐", "明星", "综艺", "电影", "电视剧", "演唱会", "票房",
    "体育", "足球", "篮球", "奥运", "冠军", "明星八卦", "热搜",
)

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


#: 宏观/大盘综述类标题关键词：综合复述稿不归属单一板块，不作为板块证据/发酵簇输入。
#: 注意：不得收录裸关键词“早盘/盘前/美联储/美国CPI/欧洲央行/日本央行/美国PPI/非农就业”，
#: 否则会误杀纯海外临床/技术突破电报与宏观事实（降息/CPI/PPI/非农）。
_MACRO_DIGEST_TITLE_KEYWORDS: tuple[str, ...] = (
    "投资避雷针",
    "午评",
    "收评",
    "股市午报",
    "午报",
    "14点快评",
    "盘前大涨",
    "盘前大跌",
    "盘前要闻",
    "早盘高开",
    "早盘低开",
    "早盘高走",
    "早盘低走",
    "早盘要闻",
    "涨停分析",
    "涨停复盘",
    "三大指数",
    "两市",
    "沪指",
    "深成指",
    "创业板指",
    "美股收评",
    "美股收盘",
)

#: 商品期货/大宗商品词（纯涨跌播报判定使用）。
#: 注意：不收录单字金属名（铜/铝/锌/镍/锂），避免误杀铜缆/锂电/铝镁合金等产业链技术电报。
_COMMODITY_PRICE_TERMS: tuple[str, ...] = (
    "原油",
    "油价",
    "美油",
    "布油",
    "wti",
    "布伦特",
    "天然气",
    "金价",
    "银价",
    "铜价",
    "铝价",
    "锌价",
    "镍价",
    "煤价",
    "钢价",
    "锂价",
    "沪铜",
    "伦铜",
    "lme铜",
    "沪铝",
    "伦铝",
    "沪锌",
    "沪镍",
    "伦镍",
    "煤炭",
    "焦煤",
    "焦炭",
    "螺纹钢",
    "铁矿石",
    "黄金",
    "白银",
    "碳酸锂",
    "氧化铝",
    "工业硅",
    "多晶硅",
    "尿素",
    "磷肥",
    "钾肥",
    "纯碱",
    "甲醇",
    "pvc",
    "橡胶",
    "纸浆",
    "白糖",
    "大豆",
    "玉米",
    "小麦",
    "棉花",
    "生猪",
    "豆粕",
    "大宗商品",
    "商品期货",
    "期货",
)

#: 涨跌播报词（行情复述，不含实质事件）。
_PRICE_MOVE_TERMS: tuple[str, ...] = (
    "涨超",
    "跌超",
    "涨逾",
    "跌逾",
    "收涨",
    "收跌",
    "大涨",
    "大跌",
    "暴涨",
    "暴跌",
    "涨停",
    "跌停",
    "走高",
    "走低",
    "拉升",
    "跳水",
    "上涨",
    "下跌",
    "涨幅",
    "跌幅",
    "回落",
    "反弹",
    "飙升",
    "急涨",
    "急跌",
    "收高",
    "收低",
    "涨",
    "跌",
)

#: 供给/物理事件/政策/公司经营等实质词：命中任一项即不视为纯涨跌播报。
_COMMODITY_SUBSTANTIVE_TERMS: tuple[str, ...] = (
    "停产",
    "减产",
    "限产",
    "检修",
    "袭击",
    "制裁",
    "出口管制",
    "禁运",
    "罢工",
    "库存",
    "事故",
    "爆炸",
    "火灾",
    "起火",
    "获批",
    "批准",
    "突破",
    "量产",
    "首发",
    "研发",
    "临床",
    "订单",
    "中标",
    "签约",
    "合同",
    "政策",
    "补贴",
    "关税",
    "降息",
    "加息",
    "央行",
    "国务院",
    "发改委",
    "财政部",
    "公告",
    "业绩",
    "预增",
    "预亏",
    "股权",
    "上市",
    "融资",
    "收购",
    "并购",
    "扩产",
    "投产",
    "配额",
    "涨价",
    "提价",
    "限价",
    "降价",
    "跌价",
    "需求",
    "产量",
    "产能",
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


def is_overnight_important(title: str, snippet: str = "", level: str = "") -> bool:
    """隔夜 CLS 回溯过滤：``level == A`` 或命中海外科技/宏观/灾害词典。"""
    if str(level or "").strip().upper() == "A":
        return True
    text = f"{title or ''} {snippet or ''}".lower()
    return _contains_any(text, _OVERNIGHT_IMPORTANT_KEYWORDS)


def classify_noise_penalty(
    title: str,
    *,
    is_digest: bool = False,
    source: str = "",
    snippet: str = "",
) -> tuple[str, float]:
    """返回 ``(label, NoisePenalty)``：常规一手 1.0，其余按档位降权。"""
    text = f"{title or ''} {snippet or ''}".lower()
    source_text = str(source or "").strip().lower()
    if is_digest:
        return "unsplittable_digest", NOISE_PENALTY_VALUES["unsplittable_digest"]
    if source_text in {"weibo", "baidu", "toutiao", "douyin", "bilibili", "zhihu"}:
        return "entertainment", NOISE_PENALTY_VALUES["entertainment"]
    if _contains_any(text, _NOISE_ENTERTAINMENT_TERMS):
        return "entertainment", NOISE_PENALTY_VALUES["entertainment"]
    if _contains_any(text, _NOISE_LIMIT_UP_RERUN_TERMS):
        return "limit_up_rerun", NOISE_PENALTY_VALUES["limit_up_rerun"]
    if _contains_any(text, _NOISE_LHB_TERMS):
        return "lhb_flow", NOISE_PENALTY_VALUES["lhb_flow"]
    if _contains_any(text, _NOISE_INSTITUTION_FORECAST_TERMS):
        return "institution_forecast", NOISE_PENALTY_VALUES["institution_forecast"]
    return "normal", NOISE_PENALTY_VALUES["normal"]


def noise_penalty(
    title: str,
    *,
    is_digest: bool = False,
    source: str = "",
    snippet: str = "",
) -> float:
    """``NoisePenalty`` 数值快捷入口（常规 1.0 / 0.3 / 0.2 / 0.0）。"""
    return classify_noise_penalty(
        title, is_digest=is_digest, source=source, snippet=snippet,
    )[1]


def is_macro_digest_title(title: str) -> bool:
    """标题级噪声判定：宏观/大盘复述稿或问询函程序性回复（纯文本，无 IO）。"""
    text = str(title or "")
    if not text:
        return False
    if _contains_any(text, _MACRO_DIGEST_TITLE_KEYWORDS):
        return True
    return "问询函" in text and _contains_any(text, _PROCEDURAL_INQUIRY_MARKERS)


def is_commodity_price_digest_title(title: str) -> bool:
    """纯商品期货涨跌播报判定（无 IO）。

    同时命中「商品词 + 涨跌播报词」且不含供给/物理事件/政策/公司中标等实质词时返回 True；
    例如「国际油价涨超3%」「WTI原油收涨2%」「原油期货大涨」会被拦截，
    而「OPEC+宣布减产，油价大涨」「原油库存下降」等实质事件放行。
    """
    text = str(title or "")
    if not text:
        return False
    lowered = text.lower()
    if not _contains_any(lowered, _COMMODITY_PRICE_TERMS):
        return False
    if not _contains_any(lowered, _PRICE_MOVE_TERMS):
        return False
    if _contains_any(lowered, _COMMODITY_SUBSTANTIVE_TERMS):
        return False
    return True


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
    "NOISE_PENALTY_VALUES",
    "announcement_event_type",
    "classify_event_bucket",
    "classify_noise_penalty",
    "detect_direction",
    "is_commodity_price_digest_title",
    "is_macro_digest_title",
    "is_overnight_important",
    "noise_penalty",
]
