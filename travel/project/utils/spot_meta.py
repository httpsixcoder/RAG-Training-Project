"""景点 / 城市元数据工具（导入与查询两侧共用）。

改造背景：原先语料按「景点攻略 / 交通指南 / 美食推荐 / 酒店信息 / 线路推荐」
五个目录分组，导致同一座城市的信息被打散在多份文档里，检索时无法按目的地收敛。
现在统一改成「以景点（目的地）为组织维度」：

- 导入期：从文档的「城市 / 区域 / 主题」元数据行解析出 city 与 spots；
- 查询期：把识别到的地点回溯成 city，用 city 做一次范围收敛。

城市与景区是多对一关系（丽江 / 大理 / 香格里拉 → 云南），
所以这里维护一张别名表，把景区级地名折叠到文档级的 city。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 文档级 city 取值：语料以「目的地」为单位，云南各城市统一折叠到云南；
# 景区级地名（鼓浪屿 / 蜈支洲岛 …）也必须折叠到所属城市，否则按景点收敛时会漏。
CITY_ALIASES: dict[str, str] = {
    "大理": "云南", "丽江": "云南", "昆明": "云南", "香格里拉": "云南",
    "西双版纳": "云南", "腾冲": "云南", "泸沽湖": "云南", "束河": "云南",
    "喜洲": "云南", "双廊": "云南", "玉龙雪山": "云南", "蓝月谷": "云南",
    "洱海": "云南", "丽江古城": "云南", "大理古城": "云南", "拉市海": "云南",
    "阳朔": "桂林", "桂林": "桂林",
    # —— 厦门 ——
    "鼓浪屿": "厦门", "南普陀寺": "厦门", "南普陀": "厦门", "厦门大学": "厦门",
    "环岛路": "厦门", "曾厝垵": "厦门", "胡里山炮台": "厦门", "集美学村": "厦门",
    "集美": "厦门", "嘉庚公园": "厦门", "日光岩": "厦门", "菽庄花园": "厦门",
    # —— 三亚 ——
    "蜈支洲岛": "三亚", "亚龙湾": "三亚", "大东海": "三亚", "三亚湾": "三亚",
    "海棠湾": "三亚", "天涯海角": "三亚", "南山": "三亚", "西岛": "三亚",
    "大小洞天": "三亚",
    # —— 成都 ——
    "熊猫基地": "成都", "大熊猫繁育研究基地": "成都", "都江堰": "成都",
    "青城山": "成都", "宽窄巷子": "成都", "锦里": "成都", "春熙路": "成都",
    "太古里": "成都", "武侯祠": "成都", "杜甫草堂": "成都", "人民公园": "成都",
    # —— 杭州 ——
    "西湖": "杭州", "灵隐寺": "杭州", "灵隐飞来峰": "杭州", "飞来峰": "杭州",
    "西溪湿地": "杭州", "西溪": "杭州", "龙井村": "杭州", "千岛湖": "杭州",
    "河坊街": "杭州", "宋城": "杭州",
    # —— 张家界 ——
    "武陵源": "张家界", "天子山": "张家界", "袁家界": "张家界", "金鞭溪": "张家界",
    "天门山": "张家界", "凤凰古城": "张家界", "凤凰": "张家界", "宝峰湖": "张家界",
    "黄龙洞": "张家界", "十里画廊": "张家界",
}

# 已知目的地（含省级目的地），用于从自由文本里捞地名
KNOWN_CITIES: tuple[str, ...] = (
    "云南", "大理", "丽江", "昆明", "西双版纳", "香格里拉", "腾冲", "泸沽湖",
    "三亚", "海口", "三沙",
    "桂林", "阳朔", "北海",
    "张家界", "凤凰",
    "成都", "都江堰", "青城山", "乐山", "峨眉山", "九寨沟",
    "杭州", "西湖", "乌镇", "千岛湖",
    "厦门", "鼓浪屿", "泉州",
    "西安", "北京", "上海", "广州", "深圳", "苏州", "南京", "武汉", "长沙",
    "青岛", "重庆", "天津", "哈尔滨", "沈阳", "大连", "济南", "郑州", "洛阳",
    "开封", "合肥", "福州", "南昌", "南宁", "贵阳", "拉萨", "兰州", "西宁",
    "银川", "乌鲁木齐", "呼和浩特", "太原", "石家庄", "长春", "敦煌", "喀什",
    "婺源", "黄山", "武夷山", "秦皇岛", "承德",
)

# 景区级后缀：用于判断一个词是不是具体景点
SPOT_SUFFIXES: tuple[str, ...] = (
    "古城", "古镇", "景区", "公园", "湖泊", "湖", "雪山", "山", "寺", "庙", "塔",
    "宫", "博物馆", "海滩", "海湾", "湾", "岛", "洞", "泉", "温泉", "瀑布", "湿地",
    "草原", "沙漠", "码头", "索道", "广场", "夜市", "街", "村", "镇", "峡", "寨",
    "园", "谷", "峰", "岭", "基地", "学村", "炮台", "花园", "石林", "大桥",
)

# 文档/小节归类，仅用于展示与统计，不再作为检索分区
SECTION_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "tips": ("提示", "注意", "避坑", "贴士", "提醒", "须知"),
    "transport": ("交通", "机场", "高铁", "动车", "地铁", "BRT", "公交", "轮渡", "自驾", "包车", "车程"),
    "hotel": ("住宿", "酒店", "民宿", "客栈", "住哪", "片区", "房"),
    "food": ("美食", "小吃", "餐", "火锅", "菜", "吃", "米线", "海鲜", "市场", "夜市"),
    "route": ("线路", "路线", "行程", "几日", "天", "安排", "规划"),
    "overview": ("元数据", "目录", "要点", "概览", "简介", "总览"),
}

_CITY_LINE_RE = re.compile(r"(?:城市|区域|地点|目的地|地点范围)\s*[：:]\s*([^\n]{1,80})")
# 注意不要匹配「内容类型：景点攻略」——那是文档分类，不是景点
_THEME_LINE_RE = re.compile(r"(?:主题|主要看点|看点|核心景点)\s*[：:]\s*([^\n]{1,200})")
_HEADING_RE = re.compile(r"^\s*(#{2,4})\s*(.+?)\s*$", re.M)
# PDF 经 MinerU 转出的 md 没有 # 号，小节写成「一、蜈支洲岛」这种纯文本标题
NUMBERED_HEADING_RE = re.compile(r"^\s*(?:第\s*)?[一二三四五六七八九十]{1,3}\s*[、.．]\s*\S")


def is_numbered_heading(line: str) -> bool:
    """判断一行是否是「一、xxx」这类无 # 号的小节标题。"""
    text = str(line or "").strip()
    if not NUMBERED_HEADING_RE.match(text):
        return False
    # 目录行会把多个小节用空格连在一起，长度异常的一律不算标题
    return 3 <= len(text) <= 40 and text.count(" ") <= 3

# 文档分类 / 结构性词，不能当景点标签
_GENERIC_TOKENS: frozenset[str] = frozenset({
    "景点攻略", "交通指南", "美食推荐", "酒店信息", "线路推荐", "住宿指南",
    "指南", "攻略", "提示", "元数据", "目录", "要点", "概览", "简介",
    "岛内经典点位", "市区经典", "市区免费街区", "怎么选", "总览",
})
_SPLIT_RE = re.compile(r"[、，,/;；|]+")
_HEADING_NOISE_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:第?[一二三四五六七八九十百]+[、.．)）]|"
    r"\d+[、.．)）]|[（(]\d+[)）]|第\s*\d+\s*[节章])\s*"
)
_PAGE_TAIL_RE = re.compile(r"<!--.*?-->", re.S)


def _clean(text: str) -> str:
    return _PAGE_TAIL_RE.sub("", str(text or "")).strip()


def clean_section_title(title: str) -> str:
    """去掉「一、」「1.」「第 2 节」这类编号前缀，只留标题本体。"""
    text = _clean(title).lstrip("#").strip()
    text = _HEADING_NOISE_RE.sub("", text)
    return text.strip(" 　:：·-—")


def classify_section(title: str) -> str:
    """把小节标题归到 tips/transport/hotel/food/route/overview/spot。"""
    text = clean_section_title(title)
    if not text:
        return "spot"
    for name, keywords in SECTION_TYPE_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            return name
    return "spot"


def is_spot_name(word: str) -> bool:
    """粗判一个词是不是具体景点（用于过滤「岛内经典点位」这类概括词）。"""
    text = _clean(word).strip()
    if not (2 <= len(text) <= 12):
        return False
    if text in _GENERIC_TOKENS:
        return False
    if any(text.endswith(suffix) for suffix in SPOT_SUFFIXES):
        return True
    return text in CITY_ALIASES or text in KNOWN_CITIES


def city_of(place: str) -> str:
    """把一个地名折叠成文档级 city；认不出时返回空串。"""
    text = _clean(place)
    if not text:
        return ""
    if text in CITY_ALIASES:
        return CITY_ALIASES[text]
    if text in KNOWN_CITIES:
        return text
    # 允许「厦门鼓浪屿」这种城市打头的组合
    for city in KNOWN_CITIES:
        if text.startswith(city):
            return CITY_ALIASES.get(city, city)
    return ""


def cities_of(places: Iterable[str]) -> list[str]:
    """把一组地名折叠成去重后的 city 列表，保持首次出现顺序。"""
    result: list[str] = []
    for place in places or []:
        city = city_of(place)
        if city and city not in result:
            result.append(city)
    return result


def _resolve_tokens(raw: str) -> list[str]:
    """把「大理、丽江」这类行内取值拆成地名列表，并尽量折叠到 city。"""
    tokens = [t.strip() for t in _SPLIT_RE.split(_clean(raw)) if t.strip()]
    cities: list[str] = []
    for token in tokens:
        city = city_of(token)
        if not city:
            # 「云南多城市」这类描述，从整段里再捞一次已知地名
            for known in KNOWN_CITIES:
                if known in token:
                    city = CITY_ALIASES.get(known, known)
                    break
        if city and city not in cities:
            cities.append(city)
    return cities


def parse_doc_meta(md_content: str, doc_name: str = "") -> dict[str, Any]:
    """从 Markdown 语料的元数据区解析出 city 与 spots。

    语料格式（md 与 MinerU 转换后的 pdf 都一致）：
        - 城市：厦门      或   区域：大理、丽江
        - 主题：鼓浪屿、岛内经典点位、集美学村

    Returns:
        {"city": "云南", "cities": [...], "spots": [...], "doc_type": "景点攻略",
         "city_source": "metadata" | "doc_name" | "unknown"}
    """
    text = _clean(md_content)
    head = text[:4000]

    cities: list[str] = []
    for match in _CITY_LINE_RE.finditer(head):
        for city in _resolve_tokens(match.group(1)):
            if city not in cities:
                cities.append(city)
    city_source = "metadata" if cities else "unknown"

    if not cities:
        # 回退：从文件名里捞，如「厦门景点攻略.md」「云南七日经典线路.md」
        cities = _resolve_tokens(doc_name.rsplit("/", 1)[-1])
        if cities:
            city_source = "doc_name"

    spots: list[str] = []
    for match in _THEME_LINE_RE.finditer(head):
        for token in _SPLIT_RE.split(_clean(match.group(1))):
            token = clean_section_title(token)
            if token and token not in spots and token not in _GENERIC_TOKENS and len(token) <= 20:
                spots.append(token)

    # 主题行缺失（PDF 转出来的 md 常见）时，用小节标题里的小节名兜底
    heading_titles = [title for _, title in _HEADING_RE.findall(text)]
    heading_titles += [line.strip() for line in text.split("\n") if is_numbered_heading(line)]
    heading_spots: list[str] = []
    for title in heading_titles:
        cleaned = _spot_of_title(title)
        if not cleaned or cleaned in _GENERIC_TOKENS:
            continue
        if classify_section(cleaned) != "spot":
            continue
        if is_spot_name(cleaned) and cleaned not in heading_spots:
            heading_spots.append(cleaned)

    for token in heading_spots:
        if token not in spots:
            spots.append(token)

    doc_type = ""
    for name in ("景点攻略", "交通指南", "美食推荐", "酒店信息", "线路推荐", "住宿指南"):
        if name in head[:800] or name in doc_name:
            doc_type = name
            break

    return {
        "city": cities[0] if cities else "",
        "cities": cities,
        "spots": spots[:16],
        "doc_type": doc_type,
        "city_source": city_source,
    }


def _spot_of_title(title: str) -> str:
    """从小节标题里取景点名：「西湖：一座不设大门的景区」→「西湖」。"""
    cleaned = clean_section_title(title)
    if not cleaned:
        return ""
    for sep in ("：", ":", "——", "—"):
        if sep in cleaned:
            head = cleaned.split(sep, 1)[0].strip()
            if is_spot_name(head):
                return head
    return cleaned


def section_spots(title: str, doc_spots: Iterable[str], city: str = "") -> list[str]:
    """单个小节的景点标签：标题里的景点名优先，其次继承文档主题。"""
    cleaned = _spot_of_title(title)
    tags: list[str] = []
    if cleaned and is_spot_name(cleaned) and classify_section(cleaned) == "spot":
        tags.append(cleaned)
    for spot in doc_spots or []:
        if spot not in tags and is_spot_name(spot):
            tags.append(spot)
    if city and city not in tags:
        tags.insert(0, city)
    return tags[:8]


def spots_to_text(spots: Iterable[str]) -> str:
    """spots 存成逗号分隔字符串，便于 Milvus VARCHAR 存储与展示。"""
    seen: list[str] = []
    for spot in spots or []:
        value = str(spot or "").strip()
        if value and value not in seen:
            seen.append(value)
    return ",".join(seen)


def text_to_spots(text: str) -> list[str]:
    return [s for s in _SPLIT_RE.split(str(text or "")) if s.strip()]


def build_city_expr(cities: Iterable[str]) -> str:
    """生成 Milvus 过滤表达式：city in ["厦门", "三亚"]。

    这里自己拼字符串而不是用 expr_params，是因为列表参数在不同 pymilvus
    版本的格式化方式不一致（单引号 / 列表 repr），直接拼最可控。
    """
    safe: list[str] = []
    for city in cities or []:
        value = str(city or "").replace('"', "").replace("\\", "").strip()
        if value and value not in safe:
            safe.append(value)
    if not safe:
        return ""
    return "city in [" + ", ".join(f'"{c}"' for c in safe) + "]"


if __name__ == "__main__":  # pragma: no cover
    import json

    demo = """# 厦门景点攻略
## 元数据
- 城市：厦门
- 主题：鼓浪屿、岛内经典点位、集美学村
## 一、鼓浪屿
船票往返35元。
"""
    print(json.dumps(parse_doc_meta(demo, "景点攻略/厦门景点攻略.md"), ensure_ascii=False, indent=2))
    print(clean_section_title("## 二、岛内点位"), classify_section("二、岛内点位"))
    print(cities_of(["丽江", "大理", "鼓浪屿"]))
