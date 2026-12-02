"""Subject classification taxonomy and auto-classifier for HTML study workbenches."""

from __future__ import annotations

from dataclasses import dataclass
import html as html_lib
import re
from typing import Any


@dataclass(frozen=True, slots=True)
class SubjectOption:
    """Top-level academic subject with bilingual labels, preset modules, and keywords."""

    id: str
    zh: str
    en: str
    accent: str
    preset_categories: tuple[str, ...]
    keywords: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "zh": self.zh,
            "en": self.en,
            "accent": self.accent,
            "preset_categories": list(self.preset_categories),
        }


@dataclass(frozen=True, slots=True)
class StageOption:
    """Education stage / grade level."""

    id: str
    zh: str
    en: str
    keywords: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "zh": self.zh,
            "en": self.en,
        }


STAGE_OPTIONS: tuple[StageOption, ...] = (
    StageOption(
        id="primary",
        zh="小学",
        en="Primary",
        keywords=("小学", "小升初", "一年级", "二年级", "三年级", "四年级", "五年级", "六年级", "primary school", "elementary"),
    ),
    StageOption(
        id="junior-high",
        zh="初中",
        en="Junior High",
        keywords=("初中", "中考", "七年级", "八年级", "九年级", "初一", "初二", "初三", "junior high", "middle school"),
    ),
    StageOption(
        id="senior-high",
        zh="高中",
        en="Senior High",
        keywords=("高中", "高考", "高一", "高二", "高三", "必修", "选择性必修", "选修", "senior high", "high school"),
    ),
    StageOption(
        id="university",
        zh="大学 / 考研",
        en="University",
        keywords=("大学", "本科", "考研", "高等数学", "线性代数", "概率论", "university", "college", "undergraduate"),
    ),
    StageOption(
        id="general",
        zh="通用",
        en="General",
        keywords=(),
    ),
)

SUBJECT_OPTIONS: tuple[SubjectOption, ...] = (
    SubjectOption(
        id="math",
        zh="数学",
        en="Mathematics",
        accent="blue",
        preset_categories=(
            "集合与常用逻辑",
            "函数与基本初等函数",
            "导数与微积分",
            "三角函数与解三角形",
            "平面向量与复数",
            "数列与不等式",
            "立体几何",
            "解析几何与圆锥曲线",
            "概率与统计",
            "线性代数与竞赛",
        ),
        keywords=(
            "数学", "函数", "指数函数", "对数函数", "幂函数", "三角函数", "诱导公式", "导数", "微积分",
            "圆锥曲线", "椭圆", "双曲线", "抛物线", "向量", "数列", "不等式", "立体几何", "解析几何",
            "概率", "统计", "定义域", "值域", "单调性", "奇偶性", "方程", "矩阵", "行列式",
            "mathematics", "calculus", "algebra", "geometry", "trigonometry", "logarithm",
        ),
    ),
    SubjectOption(
        id="physics",
        zh="物理",
        en="Physics",
        accent="indigo",
        preset_categories=(
            "运动学与力学",
            "牛顿运动定律",
            "曲线运动与万有引力",
            "机械能与动量",
            "静电场与电路",
            "磁场与电磁感应",
            "机械振动与光学",
            "热学与近代物理",
            "物理实验专题",
        ),
        keywords=(
            "物理", "力学", "牛顿", "受力分析", "加速度", "动量", "机械能", "万有引力", "电场", "磁场",
            "电磁感应", "洛伦兹力", "安培力", "欧姆定律", "电路", "折射", "干涉", "热力学", "光电效应",
            "physics", "mechanics", "kinematics", "electromagnetism", "optics", "thermodynamics",
        ),
    ),
    SubjectOption(
        id="chemistry",
        zh="化学",
        en="Chemistry",
        accent="emerald",
        preset_categories=(
            "物质结构与元素周期律",
            "化学反应速率与平衡",
            "水溶液中的离子平衡",
            "电化学基础",
            "常见无机物及其应用",
            "有机化学基础",
            "化学实验与工艺流程",
        ),
        keywords=(
            "化学", "元素周期", "氧化还原", "离子反应", "摩尔", "物质的量", "化学平衡", "电离", "水解",
            "原电池", "电解池", "无机", "有机", "烃", "官能团", "滴定", "化学方程式",
            "chemistry", "organic", "inorganic", "stoichiometry", "electrochemistry",
        ),
    ),
    SubjectOption(
        id="biology",
        zh="生物",
        en="Biology",
        accent="green",
        preset_categories=(
            "细胞的分子与结构",
            "细胞代谢（呼吸与光合）",
            "遗传与孟德尔定律",
            "基因表达与变异进化",
            "生命活动稳态与调节",
            "种群群落与生态系统",
            "发酵与基因细胞工程",
        ),
        keywords=(
            "生物", "细胞", "光合作用", "呼吸作用", "有丝分裂", "减数分裂", "遗传", "孟德尔", "基因",
            "DNA", "RNA", "染色体", "神经调节", "体液调节", "免疫", "生态系统", "蛋白质", "酶",
            "biology", "genetics", "cell", "photosynthesis", "metabolism", "ecology",
        ),
    ),
    SubjectOption(
        id="chinese",
        zh="语文",
        en="Chinese",
        accent="amber",
        preset_categories=(
            "古诗词鉴赏与默写",
            "文言文实词虚词与句式",
            "现代文阅读技巧",
            "语言文字运用与成语",
            "议论文与写作素材",
            "名著导读与文学常识",
        ),
        keywords=(
            "语文", "古诗", "诗词", "文言文", "实词", "虚词", "修辞", "现代文", "阅读理解", "作文",
            "议论文", "成语", "病句", "文学常识", "鲁迅", "红楼梦", "论语",
        ),
    ),
    SubjectOption(
        id="english",
        zh="英语",
        en="English",
        accent="sky",
        preset_categories=(
            "核心词汇与词根词缀",
            "时态语态与从句语法",
            "非谓语动词与虚拟语气",
            "阅读理解与七选五",
            "完形填空与语法填空",
            "书面表达与读后续写",
        ),
        keywords=(
            "英语", "词汇", "单词", "短语", "语法", "时态", "定语从句", "状语从句", "名词性从句",
            "非谓语", "虚拟语气", "完形填空", "读后续写", "english", "grammar", "vocabulary", "tense",
        ),
    ),
    SubjectOption(
        id="history",
        zh="历史",
        en="History",
        accent="orange",
        preset_categories=(
            "中国古代史",
            "中国近代史",
            "中国现代史",
            "世界古代与近代史",
            "世界现代史",
            "中外历史时间轴对比",
        ),
        keywords=(
            "历史", "朝代", "秦汉", "唐宋", "明清", "辛亥革命", "抗日战争", "工业革命", "文艺复兴",
            "冷战", "世界史", "近代史", "古代史", "时间轴", "history", "dynasty",
        ),
    ),
    SubjectOption(
        id="geography",
        zh="地理",
        en="Geography",
        accent="teal",
        preset_categories=(
            "地球运动与地图",
            "大气环流与气候",
            "水循环与洋流",
            "地表形态与地质作用",
            "人口城市与产业区位",
            "区域地理与可持续发展",
        ),
        keywords=(
            "地理", "经纬", "地球运动", "大气环流", "季风", "气候", "洋流", "水循环", "地质", "地貌",
            "区位", "人口", "城市化", "等高线", "geography", "climate", "geology",
        ),
    ),
    SubjectOption(
        id="politics",
        zh="政治 / 道法",
        en="Civics & Politics",
        accent="rose",
        preset_categories=(
            "经济与社会",
            "政治与法治",
            "哲学与文化",
            "当代国际政治与经济",
            "法律与生活",
            "逻辑与思维",
        ),
        keywords=(
            "政治", "道法", "道德与法治", "马克思主义", "唯物论", "辩证法", "认识论", "历史唯物主义",
            "宏观调控", "市场经济", "人民代表大会", "依法治国", "民事权利", "civics", "philosophy",
        ),
    ),
    SubjectOption(
        id="computing",
        zh="计算机 / 信息",
        en="Computing & CS",
        accent="violet",
        preset_categories=(
            "编程语言基础",
            "数据结构与算法",
            "计算机组成与操作系统",
            "计算机网络与数据库",
            "人工智能与机器学习",
            "信息学竞赛（CSP/NOIP）",
        ),
        keywords=(
            "计算机", "编程", "算法", "数据结构", "二叉树", "动态规划", "图论", "操作系统", "TCP/IP",
            "数据库", "SQL", "Python", "C++", "Java", "人工智能", "神经网络", "深度学习",
            "algorithm", "data structure", "programming", "computer science",
        ),
    ),
    SubjectOption(
        id="general",
        zh="综合 / 其他",
        en="General & Other",
        accent="slate",
        preset_categories=(
            "跨学科专题",
            "学习方法与工具",
            "通识与百科",
        ),
        keywords=(),
    ),
)

SUBJECT_BY_ID: dict[str, SubjectOption] = {item.id: item for item in SUBJECT_OPTIONS}
STAGE_BY_ID: dict[str, StageOption] = {item.id: item for item in STAGE_OPTIONS}

_SUBJECT_ALIASES: dict[str, str] = {
    "数学": "math",
    "数学与逻辑": "math",
    "mathematics": "math",
    "maths": "math",
    "物理": "physics",
    "化学": "chemistry",
    "生物": "biology",
    "语文": "chinese",
    "中文": "chinese",
    "英语": "english",
    "外语": "english",
    "历史": "history",
    "地理": "geography",
    "政治": "politics",
    "道法": "politics",
    "道德与法治": "politics",
    "思政": "politics",
    "计算机": "computing",
    "信息技术": "computing",
    "信息学": "computing",
    "编程": "computing",
    "cs": "computing",
    "其他": "general",
    "综合": "general",
    "通用": "general",
    "other": "general",
}

_STAGE_ALIASES: dict[str, str] = {
    "小学": "primary",
    "初中": "junior-high",
    "高中": "senior-high",
    "大学": "university",
    "本科": "university",
    "考研": "university",
    "通用": "general",
    "全学段": "general",
}

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def normalize_subject(raw: str | None, *, fallback: str = "") -> str:
    value = str(raw or "").strip().lower()
    if not value:
        return fallback
    if value in SUBJECT_BY_ID:
        return value
    if value in _SUBJECT_ALIASES:
        return _SUBJECT_ALIASES[value]
    for option in SUBJECT_OPTIONS:
        if value in {option.zh.lower(), option.en.lower()}:
            return option.id
    return fallback


def normalize_stage(raw: str | None, *, fallback: str = "general") -> str:
    value = str(raw or "").strip().lower()
    if not value:
        return fallback
    if value in STAGE_BY_ID:
        return value
    if value in _STAGE_ALIASES:
        return _STAGE_ALIASES[value]
    for option in STAGE_OPTIONS:
        if value in {option.zh.lower(), option.en.lower()}:
            return option.id
    return fallback


def extract_html_title(html_text: str) -> str:
    """Extract a clean human title from ``<title>`` or ``<h1>``."""
    for pattern in (_TITLE_RE, _H1_RE):
        match = pattern.search(html_text or "")
        if match:
            cleaned = _TAG_STRIP_RE.sub("", match.group(1))
            cleaned = html_lib.unescape(re.sub(r"\s+", " ", cleaned)).strip()
            if cleaned:
                return cleaned[:160]
    return ""


def _category_hint(subject_id: str, sample: str) -> str:
    option = SUBJECT_BY_ID.get(subject_id)
    if option is None:
        return ""
    lowered = sample.lower()
    best_cat = ""
    best_score = 0
    for cat in option.preset_categories:
        # Score on meaningful 2+ char CJK tokens inside the preset category label
        tokens = [tok for tok in re.split(r"[与及（）()/、\s]+", cat) if len(tok) >= 2]
        score = sum(2 if tok.lower() in lowered else 0 for tok in tokens)
        if cat.lower() in lowered:
            score += 4
        if score > best_score:
            best_score = score
            best_cat = cat
    if best_cat:
        return best_cat
    # High-frequency math/science subtopic fallbacks
    if subject_id == "math":
        if any(k in lowered for k in ("指数", "对数", "幂函数", "定义域", "单调性")):
            return "函数与基本初等函数"
        if any(k in lowered for k in ("椭圆", "双曲线", "抛物线", "直线与圆")):
            return "解析几何与圆锥曲线"
        if any(k in lowered for k in ("正弦", "余弦", "正切", "诱导公式")):
            return "三角函数与解三角形"
    return ""


def infer_workbench_metadata(
    *,
    html_text: str,
    title: str = "",
    user_prompt: str = "",
    subject: str = "",
    category: str = "",
    stage: str = "",
) -> dict[str, str]:
    """Infer title, subject, sub-category, and stage from HTML + prompt context."""
    resolved_title = (title or "").strip() or extract_html_title(html_text)
    # Strip style/script blocks so CSS class names ("history", "table", etc.) don't skew scoring
    visible_sample = re.sub(
        r"<(?:style|script)\b[^>]*>.*?</(?:style|script)>",
        " ",
        (html_text or "")[:80_000],
        flags=re.IGNORECASE | re.DOTALL,
    )
    visible_sample = html_lib.unescape(_TAG_STRIP_RE.sub(" ", visible_sample))
    header_text = f"{resolved_title}\n{user_prompt}"
    full_sample = f"{header_text}\n{visible_sample[:12_000]}".lower()
    header_lower = header_text.lower()

    resolved_subject = normalize_subject(subject)
    if not resolved_subject:
        best_id = "general"
        best_score = 0
        for option in SUBJECT_OPTIONS:
            if option.id == "general":
                continue
            score = 0
            for kw in option.keywords:
                kw_low = kw.lower()
                if kw_low in header_lower:
                    score += 5
                elif kw_low in full_sample:
                    score += 1
            if score > best_score:
                best_score = score
                best_id = option.id
        resolved_subject = best_id

    resolved_stage = normalize_stage(stage, fallback="")
    if not resolved_stage:
        resolved_stage = "general"
        for st in STAGE_OPTIONS:
            if st.id == "general":
                continue
            if any(kw.lower() in header_lower for kw in st.keywords) or any(
                kw.lower() in full_sample for kw in st.keywords
            ):
                resolved_stage = st.id
                break

    resolved_category = (category or "").strip()[:80]
    if not resolved_category:
        resolved_category = _category_hint(resolved_subject, f"{header_text}\n{visible_sample[:6000]}")

    if not resolved_title:
        subj_label = SUBJECT_BY_ID.get(resolved_subject, SUBJECT_BY_ID["general"]).zh
        resolved_title = f"{subj_label}知识点复习工作台"

    return {
        "title": resolved_title[:160],
        "subject": resolved_subject,
        "category": resolved_category,
        "stage": resolved_stage,
    }


__all__ = [
    "STAGE_BY_ID",
    "STAGE_OPTIONS",
    "SUBJECT_BY_ID",
    "SUBJECT_OPTIONS",
    "StageOption",
    "SubjectOption",
    "extract_html_title",
    "infer_workbench_metadata",
    "normalize_stage",
    "normalize_subject",
]
