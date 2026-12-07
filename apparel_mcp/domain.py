"""Deterministic domain dictionaries and normalizers.

All mappings are plain Python data so that identical input always yields
identical output. Canonical tags mirror the tags written by ``scripts/build_db.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Canonical DB vocabularies
# ---------------------------------------------------------------------------
BIZ_TYPES: tuple[str, ...] = ("프로모션", "생산공장", "공정전문")

ITEM_TAGS: tuple[str, ...] = (
    "티셔츠/후드",
    "아우터/우븐",
    "니트",
    "의류일반",
    "가방",
    "모자",
    "잡화/액세서리",
)
APPAREL_TAGS: frozenset[str] = frozenset({"티셔츠/후드", "아우터/우븐", "니트", "의류일반"})
ACCESSORY_TAGS: frozenset[str] = frozenset({"가방", "모자", "잡화/액세서리"})

PROCESS_TAGS: tuple[str, ...] = (
    "패턴/샘플",
    "재단",
    "나염/프린팅",
    "자수",
    "철형/부자재",
    "봉제",
    "토탈생산",
)
# Processes that can be ordered as a standalone specialist job.
SPECIALTY_PROCESS_TAGS: frozenset[str] = frozenset({"재단", "나염/프린팅", "자수", "철형/부자재", "패턴/샘플"})

# ---------------------------------------------------------------------------
# Item keyword rules (first match wins; order matters: 모자 before 가방 for "스냅백",
# 티셔츠 before 아우터 for "셔츠").
# ---------------------------------------------------------------------------
ITEM_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("모자",), ("모자", "볼캡", "야구모자", "스냅백", "버킷햇", "버킷", "벙거지", "베레모", "헌팅캡", "선캡", "캡", "햇", "cap", "hat")),
    (("티셔츠/후드",), ("티셔츠", "티샤츠", "t셔츠", "tshirt", "t-shirt", "후드", "후디", "맨투맨", "스웨트", "스웻", "트레이닝", "추리닝", "저지", "져지", "폴로", "카라티", "반팔티", "긴팔티", "면티", "단체티", "반팔", "긴팔")),
    (("니트",), ("니트", "스웨터", "가디건", "카디건", "비니", "knit")),
    (("가방",), ("가방", "핸드백", "백팩", "배낭", "에코백", "토트", "숄더백", "크로스백", "클러치", "파우치", "캐리어", "bag")),
    (("가방", "잡화/액세서리"), ("지갑", "카드지갑", "가죽소품", "가죽공예")),
    (("잡화/액세서리",), ("잡화", "액세서리", "악세서리", "악세사리", "벨트", "허리띠", "키링", "스카프", "머플러", "목도리", "장갑", "양말", "넥타이", "헤어밴드", "앞치마", "에이프런", "마스크", "신발")),
    (("아우터/우븐",), ("아우터", "우븐", "자켓", "재킷", "점퍼", "코트", "패딩", "야상", "블루종", "바람막이", "조끼", "베스트", "블레이저", "정장", "수트", "셔츠", "남방", "블라우스", "바지", "팬츠", "슬랙스", "청바지", "데님", "원피스", "스커트", "치마", "작업복", "유니폼", "근무복")),
    (("의류일반",), ("의류", "옷", "단체복", "잠옷", "파자마", "속옷", "언더웨어", "레깅스", "운동복", "스포츠웨어", "골프웨어", "한복", "드레스", "웨어")),
)
ITEM_BROADER: dict[str, str] = {
    "티셔츠/후드": "의류일반",
    "아우터/우븐": "의류일반",
    "니트": "의류일반",
    "가방": "잡화/액세서리",
    "모자": "잡화/액세서리",
}

# ---------------------------------------------------------------------------
# Process keyword rules (all matches collected, emitted in PROCESS_TAGS order)
# ---------------------------------------------------------------------------
PROCESS_RULES: dict[str, tuple[str, ...]] = {
    "패턴/샘플": ("패턴", "샘플", "그레이딩", "가봉"),
    "재단": ("재단", "제단", "커팅", "컷팅", "연단"),
    "나염/프린팅": ("나염", "날염", "프린팅", "프린트", "인쇄", "전사", "실크스크린", "dtp", "dtf", "dtg"),
    "자수": ("자수", "와펜", "아플리케", "패치"),
    "철형/부자재": ("철형", "목형", "칼형", "도무송", "톰슨", "부자재", "단추", "지퍼", "라벨", "버클", "아일렛", "심지"),
    "봉제": ("봉제", "미싱", "재봉", "임가공", "cmt"),
    "토탈생산": ("토탈", "턴키", "완사입", "일괄", "oem", "odm"),
}

# ---------------------------------------------------------------------------
# biz_type aliases
# ---------------------------------------------------------------------------
BIZ_TYPE_ALIASES: dict[str, str] = {
    "프로모션": "프로모션",
    "프로모": "프로모션",
    "턴키": "프로모션",
    "생산공장": "생산공장",
    "공장": "생산공장",
    "봉제공장": "생산공장",
    "생산": "생산공장",
    "공정전문": "공정전문",
    "공정": "공정전문",
    "전문공정": "공정전문",
    "샘플실": "공정전문",
}

# ---------------------------------------------------------------------------
# Region aliases. Applied only when the whole (space-stripped) input equals a key,
# so that an explicit "동대문구" still means only 동대문구.
# ---------------------------------------------------------------------------
REGION_ALIASES: dict[str, tuple[str, ...]] = {
    # 동대문 패션타운 권역: 동대문구 + 중구 신당·광희·을지로 + 종로구 창신동
    "동대문": ("동대문구", "신당동", "광희동", "을지로", "창신동"),
    "동대문시장": ("동대문구", "신당동", "광희동", "을지로", "창신동"),
    "동대문패션타운": ("동대문구", "신당동", "광희동", "을지로", "창신동"),
    "성수": ("성수동",),
    "가산": ("가산동",),
    "가산디지털단지": ("가산동",),
    "창신": ("창신동",),
    "장위": ("장위동",),
}
REGION_STOPWORDS: frozenset[str] = frozenset({"서울", "서울시", "서울특별시", "근처", "부근", "일대", "쪽"})


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip().lower())


def normalize_item(item: str) -> list[str]:
    """Map a free-text item (e.g. "후드티") to canonical DB item tags (first rule wins)."""
    key = _compact(item)
    if not key:
        return []
    for tag in ITEM_TAGS:  # exact canonical tag input
        if key == _compact(tag):
            return [tag]
    for tags, keywords in ITEM_RULES:
        if any(kw in key for kw in keywords):
            return list(tags)
    if key == "티":
        return ["티셔츠/후드"]
    return []


def broaden_item_tags(tags: list[str]) -> list[str]:
    """Add the broader parent category (e.g. 티셔츠/후드 -> 의류일반) keeping order and uniqueness."""
    out: list[str] = list(tags)
    for t in tags:
        parent = ITEM_BROADER.get(t)
        if parent and parent not in out:
            out.append(parent)
    return out


def normalize_processes(text: str) -> list[str]:
    """Extract canonical process tags from free text, in canonical order."""
    key = _compact(text)
    if not key:
        return []
    found: list[str] = []
    for tag in PROCESS_TAGS:
        if _compact(tag) in key or any(kw in key for kw in PROCESS_RULES[tag]):
            found.append(tag)
    return found


@dataclass(frozen=True)
class BizTypeParse:
    values: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)


def normalize_biz_type(text: str) -> BizTypeParse:
    """Parse one or more biz types separated by comma/slash/space ("공정전문,생산공장")."""
    tokens = [t for t in re.split(r"[,/|\s]+", (text or "").strip()) if t]
    values: list[str] = []
    unknown: list[str] = []
    for tok in tokens:
        canon = BIZ_TYPE_ALIASES.get(tok)
        if canon is None:
            # tolerate suffixes like "프로모션업체"
            canon = next((b for b in BIZ_TYPES if b in tok), None)
        if canon is None:
            unknown.append(tok)
        elif canon not in values:
            values.append(canon)
    return BizTypeParse(values=values, unknown=unknown)


def region_term_groups(region: str) -> list[list[str]]:
    """Tokenize a region into AND-groups of OR-terms.

    "서울 성동구 성수동" -> [["성동구"], ["성수동"]]; "동대문" -> [[alias terms...]].
    """
    raw = (region or "").strip()
    if not raw:
        return []
    compact = _compact(raw)
    if compact in REGION_ALIASES:
        return [list(REGION_ALIASES[compact])]
    groups: list[list[str]] = []
    for tok in re.split(r"[\s,]+", raw):
        tok = tok.strip()
        if not tok or tok in REGION_STOPWORDS:
            continue
        tok = re.sub(r"^서울(특별)?시?", "", tok) or tok
        alias = REGION_ALIASES.get(_compact(tok))
        groups.append(list(alias) if alias else [tok])
    return groups
