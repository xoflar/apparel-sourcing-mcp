"""Deterministic ETL pipeline: data/raw/*.csv -> data/manufacturers.db (SQLite).

Processes Seoul apparel, sewing, textile-printing, embroidery, cutting, pattern,
die-cutting/trims, bag, hat, accessories, and promotion businesses using strictly
rule-based filtering, deduplication, tagging, and Kakao Map URL generation.
"""

from __future__ import annotations

import csv
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

# Windows Conda safeguard: ensure Library\bin is on DLL/PATH search before importing sqlite3
if os.name == "nt":
    _conda_lib_bin = Path(sys.prefix) / "Library" / "bin"
    if _conda_lib_bin.is_dir():
        os.environ["PATH"] = f"{_conda_lib_bin};{os.environ.get('PATH', '')}"
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(_conda_lib_bin))

import sqlite3

# Allow sibling module import whether run as `python scripts/build_db.py` or module
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_business_status import (  # noqa: E402
    DEFAULT_PUBLIC_DATA_STATUS,
    check_business_statuses,
    is_raw_status_active,
    normalize_biz_no,
    resolve_record_status,
)

# Ensure UTF-8 console output on Windows
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "data" / "manufacturers.db"

CANDIDATE_ENCODINGS = ("utf-8-sig", "utf-8", "cp949", "euc-kr")

# ---------------------------------------------------------------------------
# 1. Seoul Region Constants & Address Parsers
# ---------------------------------------------------------------------------
SEOUL_SIGUNGU_LIST = (
    "종로구", "중구", "용산구", "성동구", "광진구",
    "동대문구", "중랑구", "성북구", "강북구", "도봉구",
    "노원구", "은평구", "서대문구", "마포구", "양천구",
    "강서구", "구로구", "금천구", "영등포구", "동작구",
    "관악구", "서초구", "강남구", "송파구", "강동구",
)
SEOUL_SIGUNGU_SET = set(SEOUL_SIGUNGU_LIST)
SIGUNGU_RE = re.compile(r"(?:서울(?:특별시|시)?\s*)?(" + "|".join(SEOUL_SIGUNGU_LIST) + r")")

# Matches 법정동/행정동 inside parentheses e.g. "(신당동)", "(성수동2가, 세종공장)" or in address tokens
DONG_PAREN_RE = re.compile(
    r"\(([가-힣0-9]+?(?:동[0-9]*가?|로[0-9]+가|가))(?:\s*,|\s|\))"
)
DONG_TOKEN_RE = re.compile(
    r"(?:^|\s)([가-힣]{1,8}(?:[0-9]?동|[0-9]+가))(?=\s|[0-9]|$)"
)

SEOUL_LAT_RANGE = (37.40, 37.72)
SEOUL_LNG_RANGE = (126.75, 127.22)


def is_seoul_region(sido: str, address: str) -> bool:
    sido_clean = (sido or "").strip()
    addr_clean = (address or "").strip()
    if sido_clean:
        return sido_clean.startswith("서울")
    return addr_clean.startswith("서울")


def extract_sigungu(sigungu_raw: str, address: str) -> str:
    sg = (sigungu_raw or "").strip()
    if sg in SEOUL_SIGUNGU_SET:
        return sg
    m = SIGUNGU_RE.search(address or "")
    return m.group(1) if m else ""


def extract_dong(dong_raw: str, address: str) -> str:
    d = (dong_raw or "").strip()
    if d:
        return d
    addr = address or ""
    # Prefer parenthesized legal dong (standard in road-name addresses)
    for m in DONG_PAREN_RE.finditer(addr):
        cand = m.group(1)
        if not cand.endswith(("빌딩", "타워", "센터", "공장", "아파트")):
            return cand
    # Fallback to jibun-style dong token after sigungu
    after_gu = SIGUNGU_RE.split(addr, maxsplit=1)[-1]
    m2 = DONG_TOKEN_RE.search(after_gu)
    if m2:
        cand = m2.group(1)
        if not cand.endswith(("로", "길")):
            return cand
    return ""


def parse_coord(val: str, valid_range: Tuple[float, float]) -> Optional[float]:
    if not val:
        return None
    try:
        num = float(str(val).strip())
    except ValueError:
        return None
    if valid_range[0] <= num <= valid_range[1]:
        return round(num, 7)
    return None


# ---------------------------------------------------------------------------
# 2. Normalization & Deduplication Key Builders
# ---------------------------------------------------------------------------
LEGAL_ENTITY_RE = re.compile(
    r"(?:주식회사|유한회사|합자회사|합명회사|사단법인|재단법인|\(주\)|\(유\)|\(합\)|\(사\)|\(재\)|㈜|㈲)"
)
TRAILING_JU_RE = re.compile(r"(?<=[가-힣a-z0-9])주$")
NON_ALNUM_KO_RE = re.compile(r"[^가-힣a-z0-9]")

ADDR_PREFIX_ROAD_RE = re.compile(
    r"([가-힣0-9]+(?:로|길)[가-힣0-9]*)\s*(\d+(?:-\d+)?)"
)
ADDR_PREFIX_JIBUN_RE = re.compile(
    r"([가-힣0-9]+(?:동|가))\s*(\d+(?:-\d+)?)"
)


def normalize_company_name(name: str) -> str:
    s = (name or "").strip()
    s = LEGAL_ENTITY_RE.sub("", s)
    s = NON_ALNUM_KO_RE.sub("", s.lower())
    # Sangga data often appends trailing '주' without parentheses (e.g. '세미어패럴주')
    if len(s) >= 3:
        s = TRAILING_JU_RE.sub("", s)
    return s


def extract_address_prefix(sigungu: str, address: str) -> str:
    """Build a canonical address prefix (sigungu + primary road/jibun + building/lot no)."""
    addr = (address or "").strip()
    addr = re.sub(r"^서울(?:특별시|시)?\s*", "", addr)
    sg = sigungu or extract_sigungu("", address)
    if sg and addr.startswith(sg):
        body = addr[len(sg) :].strip()
    else:
        body = addr

    m_road = ADDR_PREFIX_ROAD_RE.search(body)
    if m_road:
        return f"{sg} {m_road.group(1)} {m_road.group(2)}".strip()

    m_jibun = ADDR_PREFIX_JIBUN_RE.search(body)
    if m_jibun:
        return f"{sg} {m_jibun.group(1)} {m_jibun.group(2)}".strip()

    tokens = body.split()
    return f"{sg} {' '.join(tokens[:2])}".strip()


# ---------------------------------------------------------------------------
# 3. Deterministic Exclusion & Inclusion Rule Dictionaries
# ---------------------------------------------------------------------------
# Categories from sangga_seoul.csv that are unconditionally non-target
EXCLUDED_SANGGA_MAJOR = {
    "음식", "부동산", "보건의료", "숙박", "예술·스포츠",
}
EXCLUDED_SANGGA_MIDDLE = {
    "이용·미용", "세탁", "자동차 수리·세차", "기타 가정용품 수리",
    "가전제품 수리", "컴퓨터 수리", "모터사이클 수리", "통신장비 수리",
    "장례식장", "장례식장 ", "욕탕·신체관리", "고용 알선", "여행사·보조",
    "가정용품 대여", "중고 상품 소매", "식물 소매", "음료 소매", "담배 소매",
    "연료 소매", "자동차 부품 소매", "애완동물·용품 소매", "의약·화장품 소매",
    "식료품 소매", "안경·정밀기기 소매", "시계·귀금속 소매", "가구 소매",
    "가전·통신 소매", "철물·건설자재 소매", "오락용품 소매", "법무관련",
    "법무관련 ", "회계·세무", "수의", "청소·방제", "시설관리", "조경·유지",
    "운송장비 대여", "산업용품 대여",
}
EXCLUDED_SANGGA_SMALL = {
    "세탁소", "셀프 빨래방", "의류/이불 수선업", "가죽/가방/신발 수선업",
    "의류 대여업", "가발 소매업", "침구류/커튼 소매업", "신발 소매업",
    "한복 소매업", "유아용 의류 소매업", "가방 소매업",
    "액세서리/잡화 소매업", "남성 의류 소매업", "여성 의류 소매업",
    "기타 의류 소매업",
}

# Explicit exclusion regexes for retail stores, laundries, alteration shops, and noise
EXCLUDE_RETAIL_LAUNDRY_REPAIR_RE = re.compile(
    r"세탁|클리닝|크리닝|빨래|런드리|수선|옷수선|명품수선|가방수선|신발수선|리폼|"
    r"옷가게|편집샵|멀티샵|셀렉트샵|아울렛|백화점|홈플러스|이마트|롯데마트|면세점|"
    r"구제|빈티지|중고의류|보세|부띠끄|부티크|의류매장|할인매장|직영점|대리점|"
    r"십자수|프랑스자수|리본자수|뜨개방|뜨게방|취미공방|원데이클래스|교습소|학원"
)

# Noise / false-positive product or company terms (non-apparel industries)
EXCLUDE_NOISE_NAME_RE = re.compile(
    r"봉제산|도봉제|헤나염색|두발|미용실|헤어|감자수제비|자수정|야자수|"
    r"의료재단|장학재단|문화재단|연구재단|학당재단|복지재단|교육재단|기념재단|"
    r"미싱수리|재봉틀수리|봉제기계|재봉기|지원단|치과|연타발|톰슨로이터|세차|"
    r"세븐일레븐|던킨도너츠|이니스프리|스타벅스|커피|카페|제빵|떡류|식당|음식|"
    r"무대디자인|인테리어디자인|웹디자인|출판인쇄|부동산|병원|한의원|약국|"
    r"컨설팅|소매업$|디자인업$|제조업$|서비스업$"
)

# For factory_registry.csv: exclude non-apparel industrial factories unless strong apparel match
EXCLUDE_NON_APPAREL_PRODUCT_RE = re.compile(
    r"귀금속|보석|주얼리|금속가공|기계부품|자동차부품|철도차량|반도체|LED|조명|전등|"
    r"전선|케이블|배전반|제어반|변압기|펌프|밸브|센서|컴퓨터|서버|CCTV|소프트웨어|"
    r"의료기기|의약품|화장품|식품|음료|가구|목재|종이상자|골판지|포장박스|플라스틱사출|"
    r"금형|볼스크류|실리콘몰드|토너|카트리지|안전모|헬멧|방진마스크|보건용마스크|"
    r"치과용|임플란트|안경테|렌즈|시계|악기|완구|장난감|인형(?!의류)|"
    r"전단지|카달로그|카탈로그|브로슈어|명함|신문|서적|도서|책자|출판|제본|다이어리|"
    r"현수막|간판|배너|실사출력|옵셋\s*인쇄|상업\s*용?\s*인쇄|경\s*인쇄|"
    r"(?:^|[\s,])인쇄물?(?:$|[\s,])"
)

# Strong apparel/sewing/bag/hat/accessories/process inclusion regex (used for factory_registry)
FACTORY_INCLUDE_RE = re.compile(
    r"의류|의복|봉제|(?<!헤)나염|날염|(?<!감)자수(?!정|제비)|와펜|패턴|샘플|"
    r"(?<!의료)(?<!장학)(?<!문화)(?<!연구)(?<!학당)(?<!복지)(?<!교육)재단|제단|"
    r"철형|목형|도무송|가방|핸드백|백팩|에코백|토트백|파우치|지갑|배낭|"
    r"모자|볼캡|야구모자|비니|버킷햇|잡화|패션소품|가죽소품|피혁제품|가죽제품|"
    r"어패럴|프로모션|(?<!유)(?<!크리)(?<!플래)니트|스웨터|가디건|편직|횡편|편조|"
    r"티셔츠|티샤쓰|티샤츠|후드|후디|맨투맨|스웨트|스웻|다이마루|트레이닝복|"
    r"아우터|우븐|코트|자켓|재킷|점퍼|패딩|다운|정장|수트|슈트|신사복|숙녀복|"
    r"블라우스|셔츠|와이셔츠|남방|바지|팬츠|슬랙스|청바지|데님|원피스|스커트|"
    r"겉옷|외투|여성복|남성복|아동복|유아복|캐주얼|유니폼|근무복|작업복|단체복|단체티|"
    r"운동복|스포츠웨어|스포츠의류|골프웨어|등산복|아웃도어|요가복|레깅스|수영복|"
    r"속옷|내의|란제리|잠옷|파자마|한복|모피|가죽의류|피혁의류|방한복|방수복|"
    r"양말|스타킹|타이츠|장갑|스카프|머플러|목도리|넥타이|벨트|손수건|앞치마|"
    r"헤어핀|머리핀|머리끈|헤어밴드|악세사리|액세서리|장신구|"
    r"의류부자재|패션부자재|봉제부자재|가방부자재|부자재|단추|지퍼|파스너|"
    r"직조라벨|케어라벨|의류라벨|행택|어깨패드|심지|재봉사|봉사|테이프|레이스|리본|"
    r"(?<!지원)원단|직물|직조|제직|염색|워싱|전사인쇄|열전사|승화전사|실크스크린|스크린인쇄|"
    r"티셔츠인쇄|의류인쇄|디지털프린팅|DTF|DTG|DTP"
)

# For sangga_seoul.csv (commercial stores): require strict manufacturing / process / B2B signals
SANGGA_STRONG_MFG_NAME_RE = re.compile(
    r"(?<!도)봉제(?!산|기계)|(?<!헤)나염|날염|실크스크린|스크린인쇄|전사인쇄|열전사|승화전사|"
    r"티셔츠인쇄|의류인쇄|컴퓨터자수|기계자수|자수공장|자수사|와펜|"
    r"패턴실|패턴연구|패턴랩|패턴디자인|패턴제작|(?<![가-힣])패턴|"
    r"샘플실|샘플제작|샘플개발|의류샘플|"
    r"철형|목형|도무송|"
    r"(?:의류|옷|가방|모자|니트|티셔츠|패션|가죽|피혁|양말|장갑|스카프|잡화|섬유)(?:공장|제조|제작소|생산|팩토리|프로모션|부자재)|"
    r"(?:공장|제조|팩토리)(?:의류|가방|모자|니트|패션|가죽|봉제)|"
    r"의류협동조합|봉제협동조합|패션협동조합|"
    r"의류부자재|패션부자재|봉제부자재|직조라벨|케어라벨|행택|"
    r"(?:패션|의류|어패럴|가방|모자|니트|섬유|텍스타일)(?:프로모션|OEM|ODM|기획|소싱|트레이딩)"
)

# For sangga M73209 (패션; 섬유류 및 기타 전문 디자인업): require fashion/apparel/process keyword in name
M73209_FASHION_NAME_RE = re.compile(
    r"패션|의류|의상|어패럴|섬유|텍스타일|봉제|패턴|샘플|(?<!유)(?<!크리)니트|편직|"
    r"가방|모자|가죽|피혁|프로모션|웨어|클로딩|드레스|한복|수트|테일러|맞춤|"
    r"셔츠|데님|코트|자켓|잡화|양말|스카프|(?<!지원)원단|직물|자수|나염|"
    r"유니폼|단체복|아웃도어|캐주얼|키즈|아동복|여성복|남성복|"
    r"에스무드|F&C|FnC|모델리스트|가봉",
    re.IGNORECASE,
)

# For sangga `실/섬유제품 소매업` (Dongdaemun/Jongno wholesale fabric/trims shops):
# include only explicit fabric/trim/textile wholesale/supply businesses
SANGGA_TRIM_FABRIC_NAME_RE = re.compile(
    r"직물|텍스타일|(?<!지원)원단|의류부자재|패션부자재|봉제부자재|부자재|"
    r"라벨|행택|지퍼|단추|(?<!그)레이스|리본|테이프|심지|편직|직조|제직|트레이딩|섬유"
)


# ---------------------------------------------------------------------------
# 4. Auto-Classification Keyword Dictionaries (100% Deterministic)
# ---------------------------------------------------------------------------
PROCESS_RULES: List[Tuple[str, re.Pattern]] = [
    (
        "나염/프린팅",
        re.compile(
            r"(?<!헤)나염|날염|실크스크린|스크린인쇄|전사인쇄|열전사|승화전사|전사|"
            r"티셔츠인쇄|의류인쇄|디지털프린팅|프린팅|프린트|DTF|DTG|DTP|염색|워싱|발포",
            re.IGNORECASE,
        ),
    ),
    (
        "자수",
        re.compile(
            r"(?<!감)자수(?!정|제비)|와펜|아플리케|스팽글|컴퓨터자수|기계자수|핸들자수"
        ),
    ),
    (
        "재단",
        re.compile(
            r"(?<!의료)(?<!장학)(?<!문화)(?<!연구)(?<!학당)(?<!복지)(?<!교육)재단|"
            r"제단|커팅|컷팅|자동재단|레이저재단|연단"
        ),
    ),
    (
        "패턴/샘플",
        re.compile(
            r"패턴|샘플|그레이딩|마킹|가봉|모델리스트|패션디자인|의상디자인|디자인연구|CAD|캐드",
            re.IGNORECASE,
        ),
    ),
    (
        "철형/부자재",
        re.compile(
            r"철형|목형|도무송|톰슨|부자재|단추|버튼|지퍼|파스너|라벨|행택|심지|"
            r"어깨패드|테이프|(?<!그)레이스|리본|고무줄|버클|아일렛|스냅|리벳|재봉사|봉사|"
            r"(?<!지원)원단|직물|직조|제직"
        ),
    ),
    (
        "토탈생산",
        re.compile(
            r"프로모션|OEM|ODM|토탈|완사입|기획생산|일괄생산|패션기획|의류기획|"
            r"트레이딩|소싱|어패럴|협동조합",
            re.IGNORECASE,
        ),
    ),
    (
        "봉제",
        re.compile(
            r"(?<!도)봉제(?!산|기계)|미싱|재봉|임가공|오버록|본봉|삼봉|편직|횡편|편조|"
            r"의류제조|의복제조|의류생산|의류제작|가방제조|가방공장|모자제조|모자공장"
        ),
    ),
]

PROMOTION_SIGNAL_RE = re.compile(
    r"프로모션|OEM|ODM|토탈|완사입|기획생산|패션기획|의류기획|트레이딩|소싱|"
    r"어패럴|패션디자인|디자인연구|브랜드|컬렉션|컴퍼니|인터내셔널|인터내셔날|"
    r"글로벌|F&C|FnC|코퍼레이션|무역",
    re.IGNORECASE,
)

# Pure sub-processes that qualify a business as '공정전문' when it is not a finished-goods factory
SPECIALTY_PROCESSES = {"나염/프린팅", "자수", "재단", "패턴/샘플", "철형/부자재"}

# Finished-goods signal (indicates '생산공장' rather than sub-process only)
FINISHED_GOODS_RE = re.compile(
    r"의류|의복|여성복|남성복|아동복|유아복|겉옷|정장|수트|슈트|블라우스|셔츠|바지|팬츠|"
    r"원피스|스커트|코트|자켓|재킷|점퍼|패딩|아우터|티셔츠|후드|맨투맨|트레이닝|"
    r"근무복|작업복|유니폼|단체복|운동복|스포츠웨어|스포츠의류|골프웨어|등산복|아웃도어|"
    r"속옷|내의|란제리|잠옷|수영복|한복|모피|가죽의류|(?<!유)(?<!크리)니트|스웨터|가디건|"
    r"가방|핸드백|백팩|에코백|토트백|파우치|지갑|모자|볼캡|비니|양말|장갑|스카프|머플러|넥타이|벨트|잡화"
)

ITEM_RULES: List[Tuple[str, re.Pattern]] = [
    (
        "티셔츠/후드",
        re.compile(
            r"티셔츠|티샤쓰|티샤츠|T셔츠|T-?SHIRT|후드|후디|맨투맨|스웨트|스웻|"
            r"다이마루|트레이닝|추리닝|단체티|저지|져지|폴로|카라티|반팔티|면티|컷앤소",
            re.IGNORECASE,
        ),
    ),
    (
        "아우터/우븐",
        re.compile(
            r"아우터|우븐|코트|자켓|재킷|점퍼|패딩|다운|구스|덕다운|오리털|거위털|"
            r"트렌치|야상|블루종|정장|수트|슈트|신사복|숙녀복|테일러|블라우스|셔츠|"
            r"와이셔츠|남방|바지|슬랙스|팬츠|데님|청바지|원피스|스커트|모피|가죽의류|"
            r"피혁의류|무스탕|방한복|아웃도어|등산복|바람막이|윈드브레이커|조끼|베스트|"
            r"근무복|작업복|유니폼|겉옷|외투",
            re.IGNORECASE,
        ),
    ),
    (
        "니트",
        re.compile(
            r"(?<!유)(?<!크리)(?<!플래)니트|스웨터|가디건|카디건|편직|횡편|편조|편물|"
            r"앙고라|캐시미어|KNIT",
            re.IGNORECASE,
        ),
    ),
    (
        "가방",
        re.compile(
            r"가방|핸드백|백팩|배낭|에코백|토트백|숄더백|크로스백|클러치|파우치|지갑|"
            r"가죽가방|피혁가방|피혁제품|가죽제품|트렁크|캐리어|여행가방|서류가방|책가방|"
            r"골프백|스포츠백|보스턴백|더플백|가죽공예|\bBAG\b",
            re.IGNORECASE,
        ),
    ),
    (
        "모자",
        re.compile(
            r"모자|야구모자|볼캡|스냅백|버킷햇|벙거지|비니|베레모|헌팅캡|선캡|밀짚모자|"
            r"패션모자|군모|정모|\bCAP\b|\bHAT\b",
            re.IGNORECASE,
        ),
    ),
    (
        "잡화/액세서리",
        re.compile(
            r"잡화|액세서리|악세사리|악세서리|장신구|양말|스타킹|타이츠|장갑|스카프|머플러|"
            r"목도리|숄|넥타이|보타이|벨트|허리띠|헤어핀|머리핀|머리끈|헤어밴드|브로치|"
            r"키링|와펜|패치|손수건|앞치마|에이프런|가죽소품|패션소품|부자재|단추|지퍼|"
            r"파스너|라벨|행택|리본|(?<!그)레이스|테이프|신발|구두|수제화|슬리퍼|마스크"
        ),
    ),
    (
        "의류일반",
        re.compile(
            r"의류|의복|여성의류|여성복|남성의류|남성복|아동복|유아복|유아의류|아동의류|"
            r"캐주얼|어패럴|의상|봉제의류|봉제의복|봉제제품|봉제완제품|속옷|내의|란제리|"
            r"잠옷|파자마|운동복|스포츠의류|스포츠웨어|골프웨어|요가복|레깅스|수영복|"
            r"한복|단체복|기성복|맞춤복|패션의류|드레스|웨어"
        ),
    ),
]

MOQ_HINT_RE = re.compile(r"(소량\s*생산|소량\s*제작|소량\s*가능|MOQ\s*[:=]?\s*\d+[^\s,]*)", re.IGNORECASE)
DEFAULT_MOQ_NOTE = "전화 문의 시 최소 제작 수량(MOQ) 확인 필요"

DESIGN_CAPABLE_RE = re.compile(
    r"디자인|패턴|샘플|기획|ODM|모델리스트|브랜드|프로모션|스튜디오|아뜰리에",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# 5. Record Data Model
# ---------------------------------------------------------------------------
def extract_base_address(address: str) -> str:
    """Remove floor/unit/dong/building details starting from the first ',' or '('."""
    return re.split(r"[,(]", address or "", maxsplit=1)[0].strip()


@dataclass
class ManufacturerRecord:
    name: str
    biz_type: str
    processes: List[str]
    items: List[str]
    sigungu: str
    dong: str
    address: str
    lat: Optional[float]
    lng: Optional[float]
    phone: str
    status: str
    beginner_friendly: int
    moq_note: str
    designer_available: str
    source: Set[str] = field(default_factory=set)
    # Auxiliary fields used during merging/verification (not stored in SQLite)
    biz_no: Optional[str] = None
    raw_status: Optional[str] = None
    detail_score: int = 0
    raw_text: str = ""

    def kakao_map_url(self) -> str:
        if self.lat is not None and self.lng is not None:
            return f"https://map.kakao.com/link/map/{quote(self.name, safe='')},{self.lat},{self.lng}"
        base_address = extract_base_address(self.address)
        query = base_address or f"{self.sigungu} {self.name}".strip()
        return f"https://map.kakao.com/link/search/{quote(query, safe='')}"


# ---------------------------------------------------------------------------
# 6. Classification Helpers
# ---------------------------------------------------------------------------
def classify_record(
    name: str,
    product_or_cat: str,
    source_kind: str,
    ksic_code: str = "",
) -> Tuple[str, List[str], List[str], int, str, str]:
    """Deterministically classify biz_type, processes, items, beginner_friendly, moq_note, designer_available."""
    combined = f"{name} {product_or_cat}".strip()

    # 1) Processes
    processes: List[str] = []
    for proc_name, pattern in PROCESS_RULES:
        if pattern.search(combined):
            processes.append(proc_name)

    # M73209 fashion design houses get 패턴/샘플 if no process matched yet
    if ksic_code == "M73209" and not processes:
        processes.append("패턴/샘플")

    # Registered factories producing finished goods default to 봉제 if no sub-process matched
    if not processes:
        if FINISHED_GOODS_RE.search(combined) or source_kind == "factory":
            processes.append("봉제")
        else:
            processes.append("토탈생산")

    # 2) Items
    items: List[str] = []
    for item_name, pattern in ITEM_RULES:
        if pattern.search(combined):
            items.append(item_name)
    if not items:
        items = ["미분류"]

    # 3) biz_type: 프로모션 | 생산공장 | 공정전문
    proc_set = set(processes)
    has_finished = bool(FINISHED_GOODS_RE.search(combined))
    has_promo = bool(PROMOTION_SIGNAL_RE.search(combined))

    if ksic_code == "M73209":
        # Pure pattern/sample studios vs full fashion promotion/design firms
        if "패턴/샘플" in proc_set and not has_promo and re.search(r"패턴|샘플|가봉", name):
            biz_type = "공정전문"
        else:
            biz_type = "프로모션"
            if "토탈생산" not in processes and not re.search(r"패턴|샘플", name):
                processes.append("토탈생산")
    elif "토탈생산" in proc_set and (
        "프로모션" in combined
        or re.search(r"OEM|ODM|기획|소싱|트레이딩|완사입", combined, re.IGNORECASE)
        or (source_kind != "factory" and has_promo)
    ):
        biz_type = "프로모션"
    elif (proc_set & SPECIALTY_PROCESSES) and not ("봉제" in proc_set) and not has_finished:
        biz_type = "공정전문"
    elif (proc_set & {"나염/프린팅", "자수", "재단", "패턴/샘플"}) and not re.search(
        r"봉제|의류제조|가방제조|모자제조|니트제조|생산공장", combined
    ) and not (source_kind == "factory" and has_finished and not re.search(r"나염|자수|인쇄|프린|라벨|행택|지퍼|단추|부자재|원단|직물|패턴|재단", product_or_cat)):
        biz_type = "공정전문"
    elif "철형/부자재" in proc_set and not ("봉제" in proc_set) and not re.search(
        r"여성의류|남성의류|티셔츠|코트|자켓|바지|원피스|정장|가방|모자|니트|스웨터|근무복|유니폼|속옷",
        product_or_cat,
    ):
        biz_type = "공정전문"
    elif has_promo and "토탈생산" in proc_set and not (proc_set & SPECIALTY_PROCESSES):
        biz_type = "프로모션"
    else:
        biz_type = "생산공장"

    # Keep process list clean & ordered
    ordered_procs = [p for p, _ in PROCESS_RULES if p in processes]
    if not ordered_procs:
        ordered_procs = processes

    # 4) beginner_friendly: 1 if 프로모션 or 패턴/샘플 or 토탈생산
    beginner_friendly = (
        1
        if (
            biz_type == "프로모션"
            or "패턴/샘플" in ordered_procs
            or "토탈생산" in ordered_procs
        )
        else 0
    )

    # 5) moq_note
    m_moq = MOQ_HINT_RE.search(combined)
    moq_note = m_moq.group(1).strip() if m_moq else DEFAULT_MOQ_NOTE

    # 6) designer_available: "가능" / "불가" / "문의 필요"
    if (
        biz_type == "프로모션"
        or "패턴/샘플" in ordered_procs
        or DESIGN_CAPABLE_RE.search(combined)
    ):
        designer_available = "가능"
    elif biz_type == "공정전문" and (
        set(ordered_procs) <= {"철형/부자재", "재단", "나염/프린팅", "자수"}
    ):
        designer_available = "불가"
    else:
        designer_available = "문의 필요"

    return biz_type, ordered_procs, items, beginner_friendly, moq_note, designer_available


# ---------------------------------------------------------------------------
# 7. CSV Encoding Detection & Schema-Aware Parsers
# ---------------------------------------------------------------------------
def detect_encoding(file_path: Path) -> str:
    with file_path.open("rb") as f:
        raw = f.read(65536)
    for enc in CANDIDATE_ENCODINGS:
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    for enc in CANDIDATE_ENCODINGS:
        try:
            with file_path.open("r", encoding=enc) as f:
                for _ in range(50):
                    if not f.readline():
                        break
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8-sig"


def first_non_empty(row: Dict[str, str], keys: Sequence[str]) -> str:
    for k in keys:
        v = row.get(k)
        if v and v.strip():
            return v.strip()
    return ""


def parse_factory_registry_row(
    row: Dict[str, str], source_name: str
) -> Optional[ManufacturerRecord]:
    address = (row.get("공장주소") or "").strip()
    if not is_seoul_region("", address):
        return None

    name = (row.get("회사명") or "").strip()
    product = (row.get("생산품") or "").strip()
    if not name:
        return None

    combined = f"{name} {product}"
    if EXCLUDE_RETAIL_LAUNDRY_REPAIR_RE.search(combined):
        return None
    if EXCLUDE_NOISE_NAME_RE.search(name):
        return None

    # Must match apparel/manufacturing/process inclusion keywords
    if not FACTORY_INCLUDE_RE.search(combined):
        return None

    # Exclude non-apparel industrial factories unless strongly apparel-specific
    if EXCLUDE_NON_APPAREL_PRODUCT_RE.search(product):
        # Allow only if explicit apparel/garment/trim/bag/hat/textile printing term exists
        if not re.search(
            r"의류|의복|봉제|티셔츠|여성의류|남성의류|근무복|작업복|유니폼|가방|모자|"
            r"(?<!유)(?<!크리)니트|스웨터|양말|자수|(?<!헤)나염|행택|직조라벨|케어라벨|"
            r"의류부자재|패션부자재|봉제부자재|패턴|원단",
            product,
        ):
            return None

    # Exclude standalone paper/sticker '라벨' without apparel/textile context
    if re.search(r"라벨|스티커", product) and not re.search(
        r"의류|의복|패션|봉제|섬유|행택|직조|케어|원단|가방|모자|직물|텍스타일|자수|나염|와펜",
        combined,
    ):
        return None

    # Exclude standalone medical/industrial '마스크' without apparel/textile context
    if "마스크" in product and not re.search(
        r"의류|의복|봉제|섬유|패션|원단|면|천|니트|방한", product
    ):
        return None

    sigungu = extract_sigungu("", address)
    if not sigungu:
        return None
    dong = extract_dong("", address)

    biz_type, processes, items, beginner_friendly, moq_note, designer_available = (
        classify_record(name, product, source_kind="factory")
    )

    detail_score = (
        (2 if product else 0)
        + (1 if dong else 0)
        + (1 if len(address) > 25 else 0)
        + (2 if items != ["미분류"] else 0)
    )

    return ManufacturerRecord(
        name=name,
        biz_type=biz_type,
        processes=processes,
        items=items,
        sigungu=sigungu,
        dong=dong,
        address=address,
        lat=None,
        lng=None,
        phone="",
        status=DEFAULT_PUBLIC_DATA_STATUS,
        beginner_friendly=beginner_friendly,
        moq_note=moq_note,
        designer_available=designer_available,
        source={source_name},
        detail_score=detail_score,
        raw_text=product,
    )


def build_sangga_address(row: Dict[str, str]) -> str:
    base = first_non_empty(row, ("도로명주소", "지번주소"))
    extras: List[str] = []
    bldg = (row.get("건물명") or "").strip()
    dong_info = (row.get("동정보") or "").strip()
    floor_info = (row.get("층정보") or "").strip()
    ho_info = (row.get("호정보") or "").strip()
    if bldg:
        extras.append(bldg)
    if dong_info:
        extras.append(f"{dong_info}동" if dong_info.isdigit() else dong_info)
    if floor_info:
        extras.append(f"{floor_info}층" if floor_info.lstrip("-").isdigit() else floor_info)
    if ho_info:
        extras.append(f"{ho_info}호" if ho_info.isdigit() else ho_info)
    if extras:
        return f"{base} ({', '.join(extras)})"
    return base


def parse_sangga_row(
    row: Dict[str, str], source_name: str
) -> Tuple[Optional[ManufacturerRecord], Optional[Tuple[str, str, float, float, str]]]:
    """Parse one row of sangga_seoul.csv.

    Returns:
        (record_or_None, coord_enrichment_tuple_or_None)
        coord_enrichment_tuple is (norm_name, addr_prefix, lat, lng, dong) for matching
        existing factory_registry records at the exact same normalized name & address.
    """
    sido = (row.get("시도명") or "").strip()
    base_addr = first_non_empty(row, ("도로명주소", "지번주소"))
    if not is_seoul_region(sido, base_addr):
        return None, None

    name = (row.get("상호명") or "").strip()
    if not name:
        return None, None
    branch = (row.get("지점명") or "").strip()
    full_name = f"{name} {branch}".strip() if branch else name

    sigungu = extract_sigungu(row.get("시군구명") or "", base_addr)
    if not sigungu:
        return None, None
    dong = first_non_empty(row, ("법정동명", "행정동명")) or extract_dong("", base_addr)
    lat = parse_coord(row.get("위도") or "", SEOUL_LAT_RANGE)
    lng = parse_coord(row.get("경도") or "", SEOUL_LNG_RANGE)

    coord_hint: Optional[Tuple[str, str, float, float, str]] = None
    if lat is not None and lng is not None:
        norm_n = normalize_company_name(name)
        addr_pref = extract_address_prefix(sigungu, base_addr)
        if norm_n and addr_pref:
            coord_hint = (norm_n, addr_pref, lat, lng, dong)

    major = (row.get("상권업종대분류명") or "").strip()
    middle = (row.get("상권업종중분류명") or "").strip()
    small = (row.get("상권업종소분류명") or "").strip()
    ksic_code = (row.get("표준산업분류코드") or "").strip()
    ksic_name = (row.get("표준산업분류명") or "").strip()

    # 1) Hard exclusions (non-target categories, retail, laundry, repair, noise)
    if EXCLUDE_RETAIL_LAUNDRY_REPAIR_RE.search(full_name):
        return None, coord_hint
    if EXCLUDE_NOISE_NAME_RE.search(full_name):
        return None, coord_hint

    # Direct apparel/textile/bag manufacturing KSIC (C13*, C14*, C151*)
    is_mfg_ksic = ksic_code.startswith(("C13", "C14", "C151"))

    if not is_mfg_ksic:
        if major in EXCLUDED_SANGGA_MAJOR or middle in EXCLUDED_SANGGA_MIDDLE:
            return None, coord_hint
        # Exclude education/academies unless explicit C14 manufacturing KSIC
        if major == "교육":
            return None, coord_hint
        # Exclude franchise/branch retail shops (branch names usually indicate retail outlets)
        if branch and small in EXCLUDED_SANGGA_SMALL:
            return None, coord_hint

    # 2) Inclusion logic for sangga_seoul.csv
    included = False
    if is_mfg_ksic:
        included = True
    elif ksic_code == "M73209":
        # 패션; 섬유류 및 기타 전문 디자인업 -> keep only fashion/apparel/process related names
        if M73209_FASHION_NAME_RE.search(full_name):
            included = True
    elif small == "실/섬유제품 소매업":
        # Keep fabric/trims/textile supply businesses, skip hobby knitting/embroidery
        if SANGGA_TRIM_FABRIC_NAME_RE.search(full_name) and not re.search(
            r"뜨개|뜨게|십자수|프랑스자수|자수공방|퀼트|수예|털실|손뜨개", full_name
        ):
            included = True
    elif small in EXCLUDED_SANGGA_SMALL:
        # Strict gate for retail clothing/bag/accessory categories:
        # ONLY allow explicit manufacturing/process/B2B keywords in business name
        if SANGGA_STRONG_MFG_NAME_RE.search(full_name):
            included = True
    else:
        # Other categories (e.g., 명함/간판/광고물 제작, 시각 디자인업, 기타 사업 서비스):
        # ONLY allow explicit apparel manufacturing/process keywords (exclude pure ad/event promos)
        if SANGGA_STRONG_MFG_NAME_RE.search(full_name) and not re.search(
            r"광고|전시|컨벤션|행사|투어|세일즈|인력|마케팅|이벤트|간판|현수막",
            f"{full_name} {small}",
        ):
            included = True

    if not included:
        return None, coord_hint

    address = build_sangga_address(row)
    cat_context = f"{small} {ksic_name}"
    biz_type, processes, items, beginner_friendly, moq_note, designer_available = (
        classify_record(
            full_name,
            "" if small in EXCLUDED_SANGGA_SMALL else cat_context,
            source_kind="sangga",
            ksic_code=ksic_code,
        )
    )

    detail_score = (
        (3 if lat is not None and lng is not None else 0)
        + (1 if dong else 0)
        + (1 if len(address) > 25 else 0)
        + (2 if items != ["미분류"] else 0)
    )

    rec = ManufacturerRecord(
        name=full_name,
        biz_type=biz_type,
        processes=processes,
        items=items,
        sigungu=sigungu,
        dong=dong,
        address=address,
        lat=lat,
        lng=lng,
        phone="",
        status=DEFAULT_PUBLIC_DATA_STATUS,
        beginner_friendly=beginner_friendly,
        moq_note=moq_note,
        designer_available=designer_available,
        source={source_name},
        detail_score=detail_score,
        raw_text=f"{small} / {ksic_name}",
    )
    return rec, coord_hint


def parse_generic_row(
    row: Dict[str, str], source_name: str
) -> Optional[ManufacturerRecord]:
    """Fallback parser for any additional CSV added to data/raw/ in the future."""
    name = first_non_empty(row, ("업체명", "회사명", "상호명", "사업장명", "공장명", "name"))
    address = first_non_empty(
        row, ("도로명주소", "공장주소", "소재지도로명주소", "지번주소", "소재지", "주소", "address")
    )
    sido = first_non_empty(row, ("시도명", "시도", "sido"))
    if not name or not is_seoul_region(sido, address):
        return None

    raw_status = first_non_empty(
        row, ("영업상태명", "영업상태", "상세영업상태명", "상태", "status")
    )
    active_raw, _ = is_raw_status_active(raw_status)
    if not active_raw:
        return None

    product_or_cat = " ".join(
        filter(
            None,
            [
                first_non_empty(row, ("생산품", "주요생산품", "취급품목", "품목", "items")),
                first_non_empty(row, ("업종명", "업종", "표준산업분류명", "상권업종소분류명")),
            ],
        )
    )
    combined = f"{name} {product_or_cat}"
    if EXCLUDE_RETAIL_LAUNDRY_REPAIR_RE.search(combined) or EXCLUDE_NOISE_NAME_RE.search(name):
        return None
    if not FACTORY_INCLUDE_RE.search(combined):
        return None

    sigungu = extract_sigungu(first_non_empty(row, ("시군구명", "시군구", "자치구", "sigungu")), address)
    if not sigungu:
        return None
    dong = extract_dong(first_non_empty(row, ("법정동명", "행정동명", "동", "dong")), address)
    lat = parse_coord(first_non_empty(row, ("위도", "lat", "Y")), SEOUL_LAT_RANGE)
    lng = parse_coord(first_non_empty(row, ("경도", "lng", "lon", "X")), SEOUL_LNG_RANGE)
    phone = first_non_empty(row, ("전화번호", "연락처", "대표전화", "phone"))
    biz_no = normalize_biz_no(
        first_non_empty(row, ("사업자등록번호", "사업자번호", "biz_no", "b_no"))
    )

    biz_type, processes, items, beginner_friendly, moq_note, designer_available = (
        classify_record(name, product_or_cat, source_kind="generic")
    )

    detail_score = (
        (3 if lat is not None and lng is not None else 0)
        + (2 if phone else 0)
        + (2 if product_or_cat else 0)
        + (1 if dong else 0)
    )

    return ManufacturerRecord(
        name=name,
        biz_type=biz_type,
        processes=processes,
        items=items,
        sigungu=sigungu,
        dong=dong,
        address=address,
        lat=lat,
        lng=lng,
        phone=phone,
        status=DEFAULT_PUBLIC_DATA_STATUS,
        beginner_friendly=beginner_friendly,
        moq_note=moq_note,
        designer_available=designer_available,
        source={source_name},
        biz_no=biz_no,
        raw_status=raw_status or None,
        detail_score=detail_score,
        raw_text=product_or_cat,
    )


# ---------------------------------------------------------------------------
# 8. Deduplication & Merging
# ---------------------------------------------------------------------------
DESIGNER_PRIORITY = {"가능": 3, "불가": 2, "문의 필요": 1}
BIZ_TYPE_PRIORITY = {"프로모션": 3, "공정전문": 2, "생산공장": 1}


def merge_records(existing: ManufacturerRecord, incoming: ManufacturerRecord) -> ManufacturerRecord:
    """Merge two duplicate records, retaining the richer/more detailed value for every field."""
    primary, secondary = (
        (incoming, existing)
        if incoming.detail_score > existing.detail_score
        else (existing, incoming)
    )

    # Prefer cleaner display name (with legal marker if primary has one, or longer meaningful name)
    name = primary.name if len(primary.name) >= len(secondary.name) else secondary.name

    # Union processes (preserving canonical order)
    merged_proc_set = set(primary.processes) | set(secondary.processes)
    ordered_procs = [p for p, _ in PROCESS_RULES if p in merged_proc_set]
    if not ordered_procs:
        ordered_procs = sorted(merged_proc_set)

    # Union items (drop '미분류' if any real item exists)
    merged_item_set = (set(primary.items) | set(secondary.items)) - {"미분류"}
    ordered_items = [it for it, _ in ITEM_RULES if it in merged_item_set] or ["미분류"]

    # Prefer more specific biz_type when detail scores tie, else primary (prefer factory_registry over sangga if factory has products)
    if primary.biz_type == secondary.biz_type:
        biz_type = primary.biz_type
    elif "factory_registry.csv" in primary.source and primary.raw_text:
        biz_type = primary.biz_type
    elif "factory_registry.csv" in secondary.source and secondary.raw_text:
        biz_type = secondary.biz_type
    else:
        biz_type = (
            primary.biz_type
            if BIZ_TYPE_PRIORITY[primary.biz_type] >= BIZ_TYPE_PRIORITY[secondary.biz_type]
            else secondary.biz_type
        )

    address = primary.address if len(primary.address) >= len(secondary.address) else secondary.address
    sigungu = primary.sigungu or secondary.sigungu
    dong = primary.dong or secondary.dong
    lat = primary.lat if primary.lat is not None else secondary.lat
    lng = primary.lng if primary.lng is not None else secondary.lng
    phone = primary.phone or secondary.phone
    biz_no = primary.biz_no or secondary.biz_no
    raw_status = primary.raw_status or secondary.raw_status
    beginner_friendly = max(primary.beginner_friendly, secondary.beginner_friendly)
    moq_note = (
        primary.moq_note
        if primary.moq_note != DEFAULT_MOQ_NOTE
        else secondary.moq_note
    )
    designer_available = (
        primary.designer_available
        if DESIGNER_PRIORITY[primary.designer_available] >= DESIGNER_PRIORITY[secondary.designer_available]
        else secondary.designer_available
    )

    return ManufacturerRecord(
        name=name,
        biz_type=biz_type,
        processes=ordered_procs,
        items=ordered_items,
        sigungu=sigungu,
        dong=dong,
        address=address,
        lat=lat,
        lng=lng,
        phone=phone,
        status=primary.status,
        beginner_friendly=beginner_friendly,
        moq_note=moq_note,
        designer_available=designer_available,
        source=primary.source | secondary.source,
        biz_no=biz_no,
        raw_status=raw_status,
        detail_score=max(primary.detail_score, secondary.detail_score),
        raw_text=primary.raw_text or secondary.raw_text,
    )


# ---------------------------------------------------------------------------
# 9. SQLite Storage & Verification Report
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
DROP TABLE IF EXISTS manufacturers;

CREATE TABLE manufacturers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    biz_type TEXT NOT NULL,
    processes TEXT NOT NULL,
    items TEXT NOT NULL,
    sigungu TEXT,
    dong TEXT,
    address TEXT,
    lat REAL,
    lng REAL,
    phone TEXT,
    status TEXT NOT NULL,
    beginner_friendly INTEGER NOT NULL DEFAULT 0,
    moq_note TEXT NOT NULL,
    designer_available TEXT NOT NULL,
    kakao_map_url TEXT NOT NULL,
    source TEXT NOT NULL
);

CREATE INDEX idx_manufacturers_sigungu ON manufacturers(sigungu);
CREATE INDEX idx_manufacturers_biz_type ON manufacturers(biz_type);
CREATE INDEX idx_manufacturers_beginner ON manufacturers(beginner_friendly);
CREATE INDEX idx_manufacturers_name ON manufacturers(name);
"""


def save_to_sqlite(records: List[ManufacturerRecord], db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Sort deterministically for reproducible builds
    sorted_records = sorted(
        records,
        key=lambda r: (r.sigungu, r.biz_type, normalize_company_name(r.name), r.address),
    )

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        rows = [
            (
                rec.name,
                rec.biz_type,
                ", ".join(rec.processes),
                ", ".join(rec.items),
                rec.sigungu,
                rec.dong,
                rec.address,
                rec.lat,
                rec.lng,
                rec.phone or None,
                rec.status,
                rec.beginner_friendly,
                rec.moq_note,
                rec.designer_available,
                rec.kakao_map_url(),
                ", ".join(sorted(rec.source)),
            )
            for rec in sorted_records
        ]
        conn.executemany(
            """
            INSERT INTO manufacturers (
                name, biz_type, processes, items, sigungu, dong, address,
                lat, lng, phone, status, beginner_friendly, moq_note,
                designer_available, kakao_map_url, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def print_verification_report(
    records: List[ManufacturerRecord],
    per_file_stats: Dict[str, Tuple[int, int]],
    merged_dups: int,
    enriched_coords: int,
    closed_filtered: int,
) -> None:
    print("\n" + "=" * 80)
    print("SEOUL APPAREL MANUFACTURERS DB — VERIFICATION REPORT")
    print("=" * 80)

    print("\n[0] 파이프라인 처리 통계")
    for fname, (scanned, kept) in per_file_stats.items():
        print(f"  - {fname}: 전체 {scanned:,}건 스캔 -> 필터 통과 {kept:,}건")
    print(f"  - 중복 병합 건수: {merged_dups:,}건")
    print(f"  - 좌표 보강 건수 (동일 상호+주소 매칭): {enriched_coords:,}건")
    print(f"  - 폐업/휴업 제외 건수: {closed_filtered:,}건")

    total = len(records)
    with_coords = sum(1 for r in records if r.lat is not None and r.lng is not None)
    beginner_cnt = sum(1 for r in records if r.beginner_friendly == 1)

    print(f"\n[1] 총 적재 건수: {total:,}건 (좌표 보유: {with_coords:,}건 / 초보자 추천: {beginner_cnt:,}건)")

    # 2. biz_type, sigungu top 10, processes
    biz_counter = Counter(r.biz_type for r in records)
    print("\n[2-1] biz_type별 건수")
    for k, v in biz_counter.most_common():
        print(f"  - {k:10s}: {v:5,d}건 ({v / total * 100:5.1f}%)" if total else f"  - {k}: 0건")

    sg_counter = Counter(r.sigungu or "(미상)" for r in records)
    print("\n[2-2] sigungu(자치구)별 상위 10개 건수")
    for rank, (k, v) in enumerate(sg_counter.most_common(10), start=1):
        print(f"  {rank:2d}. {k:6s}: {v:5,d}건")

    proc_counter = Counter()
    for r in records:
        for p in r.processes:
            proc_counter[p] += 1
    print("\n[2-3] processes별 건수 (복수 태그 허용)")
    for k, v in proc_counter.most_common():
        print(f"  - {k:10s}: {v:5,d}건")

    # 3. items & unclassified samples
    item_counter = Counter()
    unclassified: List[ManufacturerRecord] = []
    for r in records:
        for it in r.items:
            item_counter[it] += 1
        if r.items == ["미분류"]:
            unclassified.append(r)

    print("\n[3-1] items별 건수 (복수 태그 허용)")
    for k, v in item_counter.most_common():
        print(f"  - {k:12s}: {v:5,d}건")

    print(f"\n[3-2] 미분류 레코드 샘플 (총 {len(unclassified):,}건 중 최대 10건, 키워드 보강용)")
    if not unclassified:
        print("  (미분류 레코드 없음)")
    else:
        for idx, rec in enumerate(unclassified[:10], start=1):
            print(
                f"  {idx:2d}. [{rec.biz_type}] {rec.name} | 공정: {', '.join(rec.processes)} "
                f"| 자치구: {rec.sigungu} | 원문: {rec.raw_text or '(없음)'} "
                f"| 출처: {', '.join(sorted(rec.source))}"
            )

    print("\n" + "=" * 80)
    print(f"SQLite DB 저장 완료: {DB_PATH}")
    print("=" * 80)


# ---------------------------------------------------------------------------
# 10. Main ETL Pipeline
# ---------------------------------------------------------------------------
def run_pipeline() -> None:
    if not RAW_DIR.exists():
        print(f"[ERROR] Raw directory not found: {RAW_DIR}", file=sys.stderr)
        sys.exit(1)

    csv_files = sorted(RAW_DIR.glob("*.csv"))
    if not csv_files:
        print(f"[ERROR] No CSV files found in {RAW_DIR}", file=sys.stderr)
        sys.exit(1)

    dedup_map: Dict[Tuple[str, str], ManufacturerRecord] = {}
    sangga_coord_index: Dict[Tuple[str, str], Tuple[float, float, str]] = {}
    per_file_stats: Dict[str, Tuple[int, int]] = {}
    merged_dups = 0

    for csv_path in csv_files:
        enc = detect_encoding(csv_path)
        scanned = 0
        kept = 0
        print(f"[INFO] Reading {csv_path.name} (encoding={enc})...")

        with csv_path.open("r", encoding=enc, errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            headers = set(reader.fieldnames or [])

            if {"회사명", "생산품", "공장주소"} <= headers:
                schema_type = "factory_registry"
            elif {"상호명", "상권업종소분류명", "표준산업분류코드"} <= headers:
                schema_type = "sangga"
            else:
                schema_type = "generic"

            for row in reader:
                scanned += 1
                rec: Optional[ManufacturerRecord] = None
                if schema_type == "factory_registry":
                    rec = parse_factory_registry_row(row, csv_path.name)
                elif schema_type == "sangga":
                    rec, coord_hint = parse_sangga_row(row, csv_path.name)
                    if coord_hint is not None:
                        c_name, c_addr, c_lat, c_lng, c_dong = coord_hint
                        sangga_coord_index.setdefault((c_name, c_addr), (c_lat, c_lng, c_dong))
                else:
                    rec = parse_generic_row(row, csv_path.name)

                if rec is None:
                    continue

                kept += 1
                key = (
                    normalize_company_name(rec.name),
                    extract_address_prefix(rec.sigungu, rec.address),
                )
                if key in dedup_map:
                    dedup_map[key] = merge_records(dedup_map[key], rec)
                    merged_dups += 1
                else:
                    dedup_map[key] = rec

        per_file_stats[csv_path.name] = (scanned, kept)

    # Enrich missing coordinates for exact (normalized_name, address_prefix) matches from sangga
    enriched_coords = 0
    for key, rec in dedup_map.items():
        if rec.lat is None or rec.lng is None:
            match = sangga_coord_index.get(key)
            if match:
                rec.lat, rec.lng, matched_dong = match
                if not rec.dong and matched_dong:
                    rec.dong = matched_dong
                enriched_coords += 1

    # Business status check (NTS API if NTS_API_KEY is configured, else default public-data label)
    biz_nos = [rec.biz_no for rec in dedup_map.values() if rec.biz_no]
    nts_api_key = os.environ.get("NTS_API_KEY", "").strip()
    if biz_nos and not nts_api_key:
        print(
            f"[INFO] {len(biz_nos):,} business numbers found, but NTS_API_KEY is not set — "
            f"skipping API lookup and using '{DEFAULT_PUBLIC_DATA_STATUS}'."
        )
    nts_results = check_business_statuses(biz_nos, api_key=nts_api_key)

    final_records: List[ManufacturerRecord] = []
    closed_filtered = 0
    for rec in dedup_map.values():
        resolved_status, is_active = resolve_record_status(
            raw_status=rec.raw_status,
            biz_no=rec.biz_no,
            nts_results=nts_results,
        )
        if not is_active:
            closed_filtered += 1
            continue
        rec.status = resolved_status
        final_records.append(rec)

    save_to_sqlite(final_records, DB_PATH)
    print_verification_report(
        final_records,
        per_file_stats=per_file_stats,
        merged_dups=merged_dups,
        enriched_coords=enriched_coords,
        closed_filtered=closed_filtered,
    )


if __name__ == "__main__":
    run_pipeline()
