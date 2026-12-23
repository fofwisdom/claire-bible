"""Deterministic zero-LLM mechanical language detection (UNIFIED_PROSE_PRESENTATION_AND_LANG_DETECTION_DESIGN.md Section 4).

This module performs pure, lock-free, thread-safe language detection with zero network calls, zero I/O, and zero LLM calls. It uses ``py3langid>=0.4.0`` with immutable script-scoped ``LanguageIdentifier`` instances created once at import time, combined with Unicode script/token-mass rules and Simplified/Traditional Han disambiguation.
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Final

from py3langid.langid import MODEL_FILE, LanguageIdentifier

from . import scripts

__all__ = [
    "compatible_meta_lang",
    "detect_language",
    "normalize_bcp47",
    "resolve_content_language",
    "strip_for_language_detection",
]

_BCP47_RE: Final = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")
_REJECTED_TAGS: Final = frozenset({"und", "mul", "zxx"})

_HTML_DROP_BLOCKS_RE: Final = re.compile(r"<(pre|code|math|script|style)(?:\s[^>]*)?>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE: Final = re.compile(r"<[^>]+>")

_ADOC_FENCED_RE: Final = re.compile(r"^(?P<delim>----|\+\+\+\+|\.\.\.\.)[ \t]*\r?\n.*?\r?\n(?P=delim)[ \t]*$", re.MULTILINE | re.DOTALL)
_ADOC_ATTR_LINE_RE: Final = re.compile(r"^:[A-Za-z0-9_-]+:.*$", re.MULTILINE)
_ADOC_COMMENT_LINE_RE: Final = re.compile(r"^//.*$", re.MULTILINE)
_ADOC_BLOCK_OPTS_RE: Final = re.compile(r"^\[(?:source|stem|latexmath|listing|literal)[^\]]*\]$", re.MULTILINE | re.IGNORECASE)
_ADOC_INLINE_MACRO_RE: Final = re.compile(r"\b(?:stem|latexmath|pass):\[[^\]]*\]|\b(?:image::|xref:)[^\s\[]+\[[^\]]*\]", re.IGNORECASE)
_ADOC_INLINE_CODE_RE: Final = re.compile(r"`[^`\n]+`")
_ADOC_HEADING_RE: Final = re.compile(r"^=+\s+", re.MULTILINE)

_URL_RE: Final = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE: Final = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_MENTION_RE: Final = re.compile(r"(?:(?<=^)|(?<=[\s(\[{]))@[A-Za-z0-9_.-]+(?:@[A-Za-z0-9.-]+)?")
_ASCII_HASHTAG_RE: Final = re.compile(r"(?:(?<=^)|(?<=[\s(\[{]))#[A-Za-z0-9_]+(?=$|[\s.,;:!?)\]}])")

# Script-scoped language subsets validated against py3langid 0.4.0 labels ("no" is used; "nb" is absent from the model label set).
_LATIN_LANGS: Final[tuple[str, ...]] = (
    "en", "fr", "de", "es", "pt", "it", "nl", "ca", "gl", "da", "sv", "no", "fi", "is", "ga", "cy", "eu",
    "pl", "ro", "hu", "cs", "tr", "id", "vi",
)
_CYRILLIC_LANGS: Final[tuple[str, ...]] = ("ru", "uk", "bg", "sr")
_ARABIC_LANGS: Final[tuple[str, ...]] = ("ar", "fa", "ur")
_DEVANAGARI_LANGS: Final[tuple[str, ...]] = ("hi", "mr", "ne")

# Disjoint Simplified-only and Traditional-only high-frequency Unihan pairs for deterministic zh-Hans / zh-Hant disambiguation (avoiding shared/ambiguous characters like 天, 面, 后, 只, 里, 干, 发).
_HAN_PAIRS: Final[tuple[tuple[str, str], ...]] = (
    ("国", "國"), ("学", "學"), ("体", "體"), ("书", "書"), ("语", "語"),
    ("电", "電"), ("车", "車"), ("东", "東"), ("关", "關"), ("门", "門"),
    ("开", "開"), ("问", "問"), ("间", "間"), ("过", "過"), ("这", "這"),
    ("为", "為"), ("们", "們"), ("来", "來"), ("经", "經"), ("济", "濟"),
    ("产", "產"), ("现", "現"), ("实", "實"), ("进", "進"), ("动", "動"),
    ("见", "見"), ("观", "觀"), ("记", "記"), ("认", "認"), ("说", "說"),
    ("请", "請"), ("谢", "謝"), ("读", "讀"), ("写", "寫"), ("买", "買"),
    ("卖", "賣"), ("长", "長"), ("马", "馬"), ("鸟", "鳥"), ("鱼", "魚"),
    ("龙", "龍"), ("鸡", "雞"), ("齐", "齊"), ("齿", "齒"), ("岁", "歲"),
    ("丝", "絲"), ("织", "織"), ("纸", "紙"), ("线", "線"), ("练", "練"),
    ("组", "組"), ("结", "結"), ("给", "給"), ("统", "統"), ("继", "繼"),
    ("续", "續"), ("绝", "絕"), ("约", "約"), ("级", "級"), ("终", "終"),
    ("细", "細"), ("维", "維"), ("总", "總"), ("综", "綜"), ("广", "廣"),
    ("应", "應"), ("庙", "廟"), ("庆", "慶"), ("废", "廢"), ("归", "歸"),
    ("录", "錄"), ("当", "當"), ("寻", "尋"), ("对", "對"), ("导", "導"),
    ("专", "專"), ("尔", "爾"), ("尘", "塵"), ("尝", "嘗"), ("尽", "盡"),
    ("层", "層"), ("属", "屬"), ("岛", "島"), ("师", "師"), ("帅", "帥"),
    ("币", "幣"), ("帮", "幫"), ("爱", "愛"), ("罢", "罷"), ("报", "報"),
    ("备", "備"), ("笔", "筆"), ("边", "邊"), ("变", "變"), ("标", "標"),
    ("财", "財"), ("参", "參"), ("残", "殘"), ("场", "場"), ("厂", "廠"),
    ("彻", "徹"), ("称", "稱"), ("惩", "懲"), ("迟", "遲"), ("冲", "衝"),
    ("虫", "蟲"), ("筹", "籌"), ("处", "處"), ("触", "觸"), ("辞", "辭"),
    ("丛", "叢"), ("达", "達"), ("带", "帶"), ("单", "單"), ("担", "擔"),
    ("弹", "彈"), ("胆", "膽"), ("灯", "燈"), ("敌", "敵"), ("垫", "墊"),
    ("钓", "釣"), ("调", "調"), ("顶", "頂"), ("订", "訂"), ("冻", "凍"),
    ("栋", "棟"), ("独", "獨"), ("赌", "賭"), ("锻", "鍛"), ("队", "隊"),
    ("顿", "頓"), ("夺", "奪"), ("额", "額"), ("恶", "惡"), ("儿", "兒"),
    ("罚", "罰"), ("烦", "煩"), ("范", "範"), ("饭", "飯"), ("访", "訪"),
    ("飞", "飛"), ("费", "費"), ("纷", "紛"), ("奋", "奮"), ("愤", "憤"),
    ("丰", "豐"), ("凤", "鳳"), ("肤", "膚"), ("妇", "婦"), ("负", "負"),
    ("盖", "蓋"), ("纲", "綱"), ("刚", "剛"), ("钢", "鋼"), ("顾", "顧"),
    ("贯", "貫"), ("规", "規"), ("号", "號"), ("华", "華"), ("划", "劃"),
    ("话", "話"), ("怀", "懷"), ("坏", "壞"), ("欢", "歡"), ("环", "環"),
    ("还", "還"), ("缓", "緩"), ("换", "換"), ("辉", "輝"), ("汇", "彙"),
    ("绘", "繪"), ("浑", "渾"), ("获", "獲"), ("击", "擊"), ("机", "機"),
    ("积", "積"), ("极", "極"), ("辑", "輯"), ("挤", "擠"), ("计", "計"),
    ("纪", "紀"), ("际", "際"), ("价", "價"), ("坚", "堅"), ("监", "監"),
    ("简", "簡"), ("减", "減"), ("检", "檢"), ("践", "踐"), ("舰", "艦"),
    ("浆", "漿"), ("奖", "獎"), ("讲", "講"), ("浇", "澆"), ("骄", "驕"),
    ("胶", "膠"), ("脚", "腳"), ("搅", "攪"), ("饺", "餃"), ("较", "較"),
    ("阶", "階"), ("洁", "潔"), ("节", "節"), ("紧", "緊"), ("锦", "錦"),
    ("仅", "僅"), ("惊", "驚"), ("竞", "競"), ("镜", "鏡"), ("纠", "糾"),
    ("旧", "舊"), ("举", "舉"), ("剧", "劇"), ("据", "據"), ("觉", "覺"),
    ("决", "決"), ("军", "軍"), ("凯", "凱"), ("劳", "勞"), ("泪", "淚"),
    ("类", "類"), ("离", "離"), ("礼", "禮"), ("历", "歷"), ("丽", "麗"),
    ("励", "勵"), ("怜", "憐"), ("连", "連"), ("帘", "簾"), ("莲", "蓮"),
    ("联", "聯"), ("脸", "臉"), ("炼", "煉"), ("粮", "糧"), ("凉", "涼"),
    ("辆", "輛"), ("辽", "遼"), ("疗", "療"), ("邻", "鄰"), ("临", "臨"),
    ("灵", "靈"), ("龄", "齡"), ("岭", "嶺"), ("领", "領"), ("刘", "劉"),
    ("笼", "籠"), ("拢", "攏"), ("楼", "樓"), ("卢", "盧"), ("炉", "爐"),
    ("鲁", "魯"), ("陆", "陸"), ("驴", "驢"), ("虑", "慮"), ("绿", "綠"),
    ("乱", "亂"), ("伦", "倫"), ("轮", "輪"), ("论", "論"), ("罗", "羅"),
    ("逻", "邏"), ("锣", "鑼"), ("妈", "媽"), ("码", "碼"), ("骂", "罵"),
    ("迈", "邁"), ("脉", "脈"), ("蛮", "蠻"), ("满", "滿"), ("猫", "貓"),
    ("贸", "貿"), ("闷", "悶"), ("弥", "彌"), ("谜", "謎"), ("绵", "綿"),
    ("缅", "緬"), ("灭", "滅"), ("鸣", "鳴"), ("铭", "銘"), ("谋", "謀"),
    ("亩", "畝"), ("内", "內"), ("拟", "擬"), ("酿", "釀"), ("宁", "寧"),
    ("农", "農"), ("浓", "濃"), ("欧", "歐"), ("盘", "盤"), ("抛", "拋"),
    ("赔", "賠"), ("辟", "闢"), ("骗", "騙"), ("飘", "飄"), ("评", "評"),
    ("凭", "憑"), ("泼", "潑"), ("铺", "鋪"), ("气", "氣"), ("弃", "棄"),
    ("签", "簽"), ("钱", "錢"), ("浅", "淺"), ("枪", "槍"), ("墙", "牆"),
    ("强", "強"), ("抢", "搶"), ("桥", "橋"), ("窃", "竊"), ("亲", "親"),
    ("轻", "輕"), ("倾", "傾"), ("穷", "窮"), ("趋", "趨"), ("区", "區"),
    ("权", "權"), ("劝", "勸"), ("却", "卻"), ("确", "確"), ("鹊", "鵲"),
    ("绕", "繞"), ("热", "熱"), ("荣", "榮"), ("锐", "銳"), ("润", "潤"),
    ("洒", "灑"), ("赛", "賽"), ("伞", "傘"), ("丧", "喪"), ("扫", "掃"),
    ("杀", "殺"), ("纱", "紗"), ("筛", "篩"), ("晒", "曬"), ("删", "刪"),
    ("闪", "閃"), ("陕", "陝"), ("伤", "傷"), ("赏", "賞"), ("烧", "燒"),
    ("设", "設"), ("审", "審"), ("婶", "嬸"), ("渗", "滲"), ("声", "聲"),
    ("绳", "繩"), ("圣", "聖"), ("胜", "勝"), ("诗", "詩"), ("狮", "獅"),
    ("湿", "濕"), ("时", "時"), ("识", "識"), ("驶", "駛"), ("势", "勢"),
    ("视", "視"), ("试", "試"), ("释", "釋"), ("饰", "飾"), ("兽", "獸"),
    ("输", "輸"), ("术", "術"), ("树", "樹"), ("竖", "豎"), ("数", "數"),
    ("双", "雙"), ("谁", "誰"), ("税", "稅"), ("顺", "順"), ("耸", "聳"),
    ("诉", "訴"), ("肃", "肅"), ("虽", "雖"), ("随", "隨"), ("孙", "孫"),
    ("损", "損"), ("缩", "縮"), ("锁", "鎖"), ("态", "態"), ("摊", "攤"),
    ("滩", "灘"), ("谈", "談"), ("坛", "壇"), ("叹", "嘆"), ("汤", "湯"),
    ("烫", "燙"), ("涛", "濤"), ("讨", "討"), ("腾", "騰"), ("铁", "鐵"),
    ("厅", "廳"), ("听", "聽"), ("铜", "銅"), ("头", "頭"), ("图", "圖"),
    ("团", "團"), ("脱", "脫"), ("弯", "彎"), ("湾", "灣"), ("顽", "頑"),
    ("万", "萬"), ("网", "網"), ("违", "違"), ("伟", "偉"), ("伪", "偽"),
    ("卫", "衛"), ("温", "溫"), ("闻", "聞"), ("纹", "紋"), ("稳", "穩"),
    ("窝", "窩"), ("卧", "臥"), ("污", "汙"), ("无", "無"), ("务", "務"),
    ("误", "誤"), ("雾", "霧"), ("牺", "犧"), ("锡", "錫"), ("习", "習"),
    ("袭", "襲"), ("戏", "戲"), ("狭", "狹"), ("吓", "嚇"), ("纤", "纖"),
    ("鲜", "鮮"), ("闲", "閒"), ("贤", "賢"), ("显", "顯"), ("险", "險"),
    ("县", "縣"), ("宪", "憲"), ("献", "獻"), ("乡", "鄉"), ("详", "詳"),
    ("响", "響"), ("项", "項"), ("销", "銷"), ("嚣", "囂"), ("晓", "曉"),
    ("协", "協"), ("谐", "諧"), ("泄", "洩"), ("泻", "瀉"), ("兴", "興"),
    ("汹", "洶"), ("绣", "繡"), ("虚", "虛"), ("须", "須"), ("许", "許"),
    ("叙", "敘"), ("悬", "懸"), ("选", "選"), ("讯", "訊"), ("训", "訓"),
    ("压", "壓"), ("鸦", "鴉"), ("鸭", "鴨"), ("哑", "啞"), ("亚", "亞"),
    ("烟", "煙"), ("严", "嚴"), ("盐", "鹽"), ("颜", "顏"), ("厌", "厭"),
    ("艳", "豔"), ("验", "驗"), ("扬", "揚"), ("阳", "陽"), ("养", "養"),
    ("摇", "搖"), ("遥", "遙"), ("药", "藥"), ("爷", "爺"), ("业", "業"),
    ("叶", "葉"), ("页", "頁"), ("医", "醫"), ("仪", "儀"), ("遗", "遺"),
    ("译", "譯"), ("谊", "誼"), ("议", "議"), ("亿", "億"), ("阴", "陰"),
    ("银", "銀"), ("饮", "飲"), ("婴", "嬰"), ("鹰", "鷹"), ("营", "營"),
    ("蝇", "蠅"), ("拥", "擁"), ("佣", "傭"), ("踊", "踴"), ("优", "優"),
    ("忧", "憂"), ("邮", "郵"), ("犹", "猶"), ("娱", "娛"), ("渔", "漁"),
    ("与", "與"), ("狱", "獄"), ("预", "預"), ("员", "員"), ("园", "園"),
    ("圆", "圓"), ("缘", "緣"), ("远", "遠"), ("愿", "願"), ("跃", "躍"),
    ("悦", "悅"), ("阅", "閱"), ("云", "雲"), ("匀", "勻"), ("陨", "隕"),
    ("晕", "暈"), ("运", "運"), ("韵", "韻"), ("杂", "雜"), ("灾", "災"),
    ("载", "載"), ("暂", "暫"), ("赞", "讚"), ("脏", "髒"), ("枣", "棗"),
    ("择", "擇"), ("泽", "澤"), ("责", "責"), ("贼", "賊"), ("赠", "贈"),
    ("债", "債"), ("斩", "斬"), ("战", "戰"), ("张", "張"), ("涨", "漲"),
    ("账", "賬"), ("胀", "脹"), ("赵", "趙"), ("针", "針"), ("侦", "偵"),
    ("诊", "診"), ("阵", "陣"), ("镇", "鎮"), ("争", "爭"), ("睁", "睜"),
    ("证", "證"), ("郑", "鄭"), ("职", "職"), ("执", "執"), ("质", "質"),
    ("钟", "鐘"), ("肿", "腫"), ("种", "種"), ("众", "眾"), ("轴", "軸"),
    ("皱", "皺"), ("骤", "驟"), ("昼", "晝"), ("猪", "豬"), ("诸", "諸"),
    ("嘱", "囑"), ("驻", "駐"), ("筑", "築"), ("砖", "磚"), ("转", "轉"),
    ("赚", "賺"), ("庄", "莊"), ("装", "裝"), ("状", "狀"), ("准", "準"),
    ("资", "資"), ("踪", "蹤"), ("纵", "縱"), ("钻", "鑽"), ("龟", "龜"),
    ("个", "個"), ("馆", "館"),
)
_SIMP_RAW: Final[frozenset[str]] = frozenset(s for s, t in _HAN_PAIRS if s != t)
_TRAD_RAW: Final[frozenset[str]] = frozenset(t for s, t in _HAN_PAIRS if s != t)
_SHARED_HAN: Final[frozenset[str]] = _SIMP_RAW & _TRAD_RAW
_SIMP_ONLY: Final[frozenset[str]] = _SIMP_RAW - _SHARED_HAN
_TRAD_ONLY: Final[frozenset[str]] = _TRAD_RAW - _SHARED_HAN


def _build_identifier(langs: tuple[str, ...]) -> LanguageIdentifier:
    ident = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
    known = set(ident.labels)
    valid = [code for code in langs if code in known]
    if len(valid) != len(langs):
        missing = sorted(set(langs) - known)
        raise RuntimeError(f"Unsupported py3langid labels: {missing}")
    ident.set_languages(valid)
    return ident


_LATIN_IDENT: Final[LanguageIdentifier] = _build_identifier(_LATIN_LANGS)
_CYRILLIC_IDENT: Final[LanguageIdentifier] = _build_identifier(_CYRILLIC_LANGS)
_ARABIC_IDENT: Final[LanguageIdentifier] = _build_identifier(_ARABIC_LANGS)
_DEVANAGARI_IDENT: Final[LanguageIdentifier] = _build_identifier(_DEVANAGARI_LANGS)

_SCRIPT_IDENTS: Final[tuple[tuple[str, LanguageIdentifier], ...]] = (
    ("Latin", _LATIN_IDENT),
    ("Cyrillic", _CYRILLIC_IDENT),
    ("Arabic", _ARABIC_IDENT),
    ("Devanagari", _DEVANAGARI_IDENT),
)

_SINGLE_LANG_SCRIPTS: Final[tuple[tuple[str, str], ...]] = (
    ("Greek", "el"),
    ("Thai", "th"),
    ("Hebrew", "he"),
    ("Armenian", "hy"),
    ("Georgian", "ka"),
)

_SCRIPTS_MAP: Final[dict[str, str]] = {
    "Hang": "Hangul",
    "Hira": "Kana",
    "Kana": "Kana",
    "Hani": "Han",
    "Latn": "Latin",
    "Cyrl": "Cyrillic",
    "Arab": "Arabic",
    "Grek": "Greek",
    "Thai": "Thai",
    "Hebr": "Hebrew",
    "Armn": "Armenian",
    "Geor": "Georgian",
    "Deva": "Devanagari",
}


def normalize_bcp47(value: str | None) -> str | None:
    """Normalize a BCP-47 language tag (lowercase primary, title-case 4-letter script, uppercase 2-letter region), rejecting ``und``/``mul``/``zxx`` and invalid tags as ``None``."""
    if not isinstance(value, str):
        return None
    raw = value.strip().replace("_", "-")
    if not raw or not _BCP47_RE.match(raw):
        return None
    parts = raw.split("-")
    primary = parts[0].lower()
    if primary in _REJECTED_TAGS:
        return None
    out = [primary]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            out.append(part[0].upper() + part[1:].lower())
        elif len(part) == 2 and part.isalpha():
            out.append(part.upper())
        else:
            out.append(part.lower())
    return "-".join(out)


def strip_for_language_detection(text: str, *, format: str = "plain") -> str:
    """Normalize to NFC and strip non-linguistic markup, URLs, emails, mentions, and ASCII hashtags."""
    cleaned = unicodedata.normalize("NFC", text or "")
    if not cleaned:
        return ""
    fmt = (format or "plain").strip().lower()
    if fmt == "html":
        cleaned = _HTML_DROP_BLOCKS_RE.sub(" ", cleaned)
        cleaned = _HTML_TAG_RE.sub(" ", cleaned)
        cleaned = html.unescape(cleaned)
    elif fmt == "adoc":
        cleaned = _ADOC_FENCED_RE.sub(" ", cleaned)
        cleaned = _ADOC_ATTR_LINE_RE.sub(" ", cleaned)
        cleaned = _ADOC_COMMENT_LINE_RE.sub(" ", cleaned)
        cleaned = _ADOC_BLOCK_OPTS_RE.sub(" ", cleaned)
        cleaned = _ADOC_INLINE_MACRO_RE.sub(" ", cleaned)
        cleaned = _ADOC_INLINE_CODE_RE.sub(" ", cleaned)
        cleaned = _ADOC_HEADING_RE.sub(" ", cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _MENTION_RE.sub(" ", cleaned)
    cleaned = _EMAIL_RE.sub(" ", cleaned)
    cleaned = _ASCII_HASHTAG_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _letter_script(ch: str) -> str | None:
    if not unicodedata.category(ch).startswith("L"):
        return None
    code = ord(ch)
    if (0x0041 <= code <= 0x005A) or (0x0061 <= code <= 0x007A):
        return "Latin"
    if (0xAC00 <= code <= 0xD7AF) or (0x1100 <= code <= 0x11FF) or (0x3130 <= code <= 0x318F):
        return "Hangul"
    if (0x3040 <= code <= 0x309F) or (0x30A0 <= code <= 0x30FF) or (0x31F0 <= code <= 0x31FF):
        return "Kana"
    if (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF) or (0xF900 <= code <= 0xFAFF):
        return "Han"
    short = scripts._script_of(ch)
    if short is None:
        return None
    return _SCRIPTS_MAP.get(short)


def _disambiguate_han(text: str) -> str:
    simp_hits = sum(1 for ch in text if ch in _SIMP_ONLY)
    trad_hits = sum(1 for ch in text if ch in _TRAD_ONLY)
    if simp_hits >= 2 and simp_hits > trad_hits * 2:
        return "zh-Hans"
    if trad_hits >= 2 and trad_hits > simp_hits * 2:
        return "zh-Hant"
    return "zh"


def detect_language(text: str, *, format: str = "plain") -> str | None:
    """Deterministically detect the primary BCP-47 language tag of ``text``, or return ``None`` when short or indeterminate."""
    cleaned = strip_for_language_detection(text, format=format)
    if not cleaned:
        return None

    counts: dict[str, int] = {
        "Hangul": 0,
        "Kana": 0,
        "Han": 0,
        "Latin": 0,
        "Cyrillic": 0,
        "Arabic": 0,
        "Greek": 0,
        "Thai": 0,
        "Hebrew": 0,
        "Armenian": 0,
        "Georgian": 0,
        "Devanagari": 0,
    }
    total_letters = 0
    for ch in cleaned:
        if not unicodedata.category(ch).startswith("L"):
            continue
        total_letters += 1
        sc = _letter_script(ch)
        if sc is not None:
            counts[sc] += 1

    if total_letters == 0:
        return None

    alpha_tokens = 0
    ko_tokens = 0
    ja_tokens = 0
    han_tokens = 0
    for tok in cleaned.split():
        has_letter = False
        has_ko = False
        has_ja = False
        has_han = False
        for ch in tok:
            if not unicodedata.category(ch).startswith("L"):
                continue
            has_letter = True
            sc = _letter_script(ch)
            if sc == "Hangul":
                has_ko = True
            elif sc == "Kana":
                has_ja = True
            elif sc == "Han":
                has_han = True
        if has_letter:
            alpha_tokens += 1
            if has_ko:
                ko_tokens += 1
            if has_ja:
                ja_tokens += 1
            if has_han:
                han_tokens += 1

    hangul = counts["Hangul"]
    kana = counts["Kana"]
    han = counts["Han"]
    latin = counts["Latin"]

    tok_ko = (ko_tokens / alpha_tokens) if alpha_tokens else 0.0
    tok_ja = (ja_tokens / alpha_tokens) if alpha_tokens else 0.0
    tok_han = (han_tokens / alpha_tokens) if alpha_tokens else 0.0

    # Mixed-script technical prose rules (CJK + Latin).
    if hangul >= 2 and hangul >= kana and (tok_ko >= 0.30 or hangul * 2.5 >= latin):
        return "ko"
    if kana >= 2 and (tok_ja >= 0.25 or (kana + han) * 2.5 >= latin):
        return "ja"
    if han >= 2 and hangul == 0 and kana == 0 and (han * 2.5 >= latin or tok_han >= 0.30):
        return _disambiguate_han(cleaned)

    # Single-language unambiguous scripts.
    for script_name, tag in _SINGLE_LANG_SCRIPTS:
        if counts[script_name] >= 3 and counts[script_name] / total_letters >= 0.70:
            return tag

    # Same-script statistical disambiguation via immutable script-scoped py3langid identifiers.
    dominant_name, dominant_ident = max(_SCRIPT_IDENTS, key=lambda pair: counts[pair[0]])
    dominant_letters = counts[dominant_name]
    if dominant_letters < 12 or alpha_tokens < 3 or dominant_letters / total_letters < 0.50:
        return None

    ranked = dominant_ident.rank(cleaned)
    if not ranked:
        return None
    top_lang, p1 = ranked[0]
    p2 = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = p1 - p2

    if dominant_letters < 25:
        if p1 >= 0.90 and margin >= 0.45:
            return top_lang
        return None
    if p1 >= 0.75 and margin >= 0.25:
        return top_lang
    return None


def resolve_content_language(explicit: str | None, text: str, *, format: str = "plain") -> str | None:
    """Return the normalized ``explicit`` BCP-47 tag if valid; otherwise run ``detect_language``."""
    norm = normalize_bcp47(explicit)
    if norm is not None:
        return norm
    return detect_language(text, format=format)


def compatible_meta_lang(text: str, candidate: str | None) -> str | None:
    """Return normalized ``candidate`` only when ``text`` is non-empty and its writing system does not contradict ``candidate``."""
    if not (text or "").strip():
        return None
    norm = normalize_bcp47(candidate)
    if norm is None:
        return None
    if scripts.can_be(text, norm) is False:
        return None
    return norm
