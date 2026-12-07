"""Tool 1 rule engine: deterministic production-route diagnosis."""

from __future__ import annotations

from typing import Any

from . import domain

ROUTE_A = "원단부터 제작까지 한 번에 맡기는 방식 (프로모션)"
ROUTE_B = "샘플실 + 소량 봉제 직진행"
ROUTE_C = "개별 공정 전문 발주"
ROUTE_D = "잡화 특화 생산"

SMALL_BATCH = 100
PROMO_MIN_WARN = 50
MAX_WARNINGS = 3

PROCESS_WARNINGS: dict[str, str] = {
    "나염/프린팅": "나염은 도안 파일(AI/PDF, 색상 수 지정)이 필요하고 색상마다 인쇄 틀 비용(판비)이 별도로 붙습니다. 원단 시험 인쇄로 발색을 먼저 확인하세요.",
    "자수": "자수는 로고를 자수 기계용 데이터로 바꾸는 작업비(펀칭비)가 별도이며 바늘 땀수·크기·색상 수에 따라 단가가 달라집니다. 로고 원본 파일을 준비하세요.",
    "재단": "재단 업체에는 원단 폭, 한 벌당 필요한 원단 길이(요척), 재단 배치도(마카) 보유 여부를 미리 알려야 버려지는 원단 여유분(로스) 없이 정확한 견적이 나옵니다.",
    "철형/부자재": "가죽·원단을 모양대로 찍어내는 칼틀(철형)은 형태마다 제작비가 들고 디자인이 바뀌면 다시 만들어야 합니다. 샘플로 형태를 확정한 뒤 제작하세요.",
    "패턴/샘플": "패턴(옷 설계도)·샘플 제작비는 본생산 단가와 별도로 청구되는 경우가 많으니 수정 가능 횟수와 비용을 먼저 확인하세요.",
}


def _clip(warnings: list[str]) -> list[str]:
    out: list[str] = []
    for w in warnings:
        if w not in out:
            out.append(w)
    return out[:MAX_WARNINGS]


def _join(tags: list[str]) -> str:
    return ", ".join(tags)


def diagnose(
    item: str,
    quantity: int = 50,
    has_pattern: bool = False,
    has_fabric: bool = False,
    extra_processes: str = "",
) -> dict[str, Any]:
    """Pure-Python deterministic diagnosis. See ``server.diagnose_production_route``."""
    input_notes: list[str] = []
    qty = int(quantity) if quantity is not None else 50
    if qty <= 0:
        input_notes.append("수량이 0 이하로 입력되어 기본값 50장으로 진단했습니다.")
        qty = 50

    item_tags = domain.normalize_item(item)
    item_tag = item_tags[0] if item_tags else ""
    proc_tags = domain.normalize_processes(extra_processes)
    item_as_process = domain.normalize_processes(item) if not item_tags else []
    if item.strip() and not item_tags and not item_as_process:
        input_notes.append(f"'{item}' 품목은 사전에 없어 의류 일반 기준으로 진단했습니다.")

    is_accessory = any(t in domain.ACCESSORY_TAGS for t in item_tags)
    extra = (extra_processes or "").replace(" ", "")
    single_process_intent = bool(item_as_process) or (
        bool(proc_tags) and any(k in extra for k in ("만", "단독", "only"))
    )
    if item_as_process and not proc_tags:
        proc_tags = item_as_process
    specialty = [p for p in proc_tags if p in domain.SPECIALTY_PROCESS_TAGS]
    extra_steps = [f"{p} (추가 공정)" for p in specialty]
    additional_searches = [{"biz_type": "공정전문", "item": "", "process": p} for p in specialty]

    # ------------------------------------------------------------------ D
    if is_accessory:
        route_code, route_name = "D", ROUTE_D
        biz = "생산공장"
        if item_tag == "모자":
            line = "모자는 모자 윗부분(크라운)·챙 봉제 전용 설비를 갖춘 캡 전문 공장에서 생산합니다"
            warnings = [
                "모자는 의류 봉제공장과 설비(모자 윗부분·챙 전용 미싱, 챙 심지 성형)가 달라 일반 의류 공장에서는 대부분 작업하지 않습니다. 모자 전문 공장을 찾으세요.",
                "로고 자수·와펜은 조각(패널) 재단 후 봉제 전에 작업해야 하므로 자수 업체와 공정 순서를 먼저 맞추세요.",
                "챙 심지 두께, 사이즈 조절 스트랩/버클, 땀받이 테이프 등 부자재 사양을 정해야 견적이 정확해집니다.",
            ]
            steps = [
                "레퍼런스·사양서 정리(형태, 원단, 로고 위치)",
                "모자 전문 공장 상담(최소 제작 수량(MOQ)·샘플 가능 여부)",
                "부자재(챙 심지·버클·스트랩·라벨) 준비",
                "재단",
                *extra_steps,
                "봉제(모자 윗부분·챙)",
                "샘플 확인 후 본생산",
            ]
        else:
            line = "가방·가죽 소품은 두꺼운 원단용 특수 미싱과 가죽 두께를 깎아 조절하는 설비(피할기)가 있는 잡화 전문 공장에서 생산합니다"
            warnings = [
                "가방·지갑 등 잡화는 의류 봉제공장과 설비(두꺼운 원단용 특수 미싱·가죽 두께 조절기)가 달라 가방/가죽 전문 공장을 따로 찾아야 합니다.",
                "가죽·두꺼운 원단은 모양대로 찍어내는 칼틀(철형) 제작비가 별도로 들고 지퍼·버클·D링 등 금속 부자재도 별도 최소 제작 수량(MOQ)이 있으니, 샘플로 형태를 확정한 뒤 철형과 부자재를 준비하세요.",
            ]
            if qty < PROMO_MIN_WARN:
                warnings.append(
                    f"{qty}장은 잡화 공장 기준으로도 소량이라 장당 단가가 크게 오르거나 거절될 수 있습니다. 샘플 제작 가능 업체부터 문의하세요."
                )
            else:
                warnings.append(
                    "부자재(지퍼·버클·웨빙·안감·라벨) 사양과 원단 종류를 미리 정해 두어야 견적과 샘플 오차가 줄어듭니다."
                )
            steps = [
                "레퍼런스·사양서 정리(사이즈·소재·부자재 목록)",
                "잡화 전문 공장 상담(최소 제작 수량(MOQ)·샘플 가능 여부)",
                "칼틀(철형)·부자재 준비",
                "재단",
                *extra_steps,
                "봉제·조립",
                "샘플 확인 후 본생산",
            ]
        if item_tag == "모자" and qty < PROMO_MIN_WARN:
            warnings[2] = f"{qty}장은 모자 공장 기준으로도 소량이라 장당 단가가 오르거나 거절될 수 있습니다. 챙 심지·버클 등 부자재 사양을 정해 샘플 가능 업체부터 문의하세요."
        summary = (
            f"'{item}'은(는) 잡화 품목입니다. {line}. "
            f"의류 공장이 아닌 잡화 특화 공장을 대상으로 {qty}장 규모 상담을 진행하세요."
        )
        process_param = _join(specialty)
    # ------------------------------------------------------------------ C
    elif (has_pattern and has_fabric) or single_process_intent:
        route_code, route_name = "C", ROUTE_C
        if specialty:
            biz = "공정전문"
            if single_process_intent:
                steps = [
                    "작업물(재단물/완제품)·도안 파일 준비",
                    *[f"{p} 전문 업체 상담(최소 제작 수량(MOQ)·단가·납기)" for p in specialty],
                    "테스트 작업(시험 인쇄/시착) 확인",
                    "본작업",
                    "검품·회수",
                ]
                summary = f"{_join(specialty)} 공정만 필요한 경우로 판단됩니다. 해당 공정 전문 업체에 직접 발주하세요."
            else:
                steps = [
                    "작업지시서·패턴·원단 준비 확인",
                    "재단",
                    *[f"{p} 전문 업체 발주" for p in specialty],
                    "봉제 공장 연계",
                    "완성·검품",
                ]
                summary = (
                    f"패턴과 원단을 모두 보유했으므로 한 번에 맡기는 방식 대신 공정별로 직접 발주하면 비용을 줄일 수 있습니다. "
                    f"핵심 공정({_join(specialty)})은 공정전문 업체, 봉제는 생산공장에 맡기세요."
                )
            warnings = [PROCESS_WARNINGS[p] for p in specialty]
            process_param = _join(specialty)
            additional_searches = [] if single_process_intent else [{"biz_type": "생산공장", "item": item_tag, "process": "봉제"}]
            # 공정전문 업체는 품목 구분 없이 작업하는 경우가 많아(items=의류일반/미분류) 품목 필터를 비움
            item_tag = ""
        else:
            biz = "생산공장"
            steps = ["작업지시서·패턴·원단 전달", "재단", "봉제(작업비만 맡기는 임가공)", "완성·검품(실밥 정리·다림질·포장)"]
            summary = (
                "패턴과 원단을 모두 보유했으므로 생산공장에 재단·봉제 작업비만 맡기는 임가공(공임) 방식이 가장 경제적입니다."
                if has_pattern and has_fabric
                else "봉제 등 단일 공정만 필요한 경우로 판단됩니다. 생산공장에 작업비만 맡기는 임가공(공임) 방식으로 문의하세요."
            )
            warnings = []
            process_param = "봉제"
        warnings += [
            "원단·패턴을 직접 제공하면 작업비만 계산하는 '임가공(공임)' 기준 견적이 나옵니다. 작업 단가와 재단 시 생기는 원단 여유분(로스) 처리 기준을 확인하세요.",
            "공정별로 업체가 나뉘면 운반·일정 관리를 직접 해야 하므로 공정 사이 납기 여유를 1주 이상 두세요.",
        ]
    # ------------------------------------------------------------------ B
    elif (has_pattern or has_fabric) and qty < SMALL_BATCH:
        route_code, route_name = "B", ROUTE_B
        biz = "생산공장"
        steps = [
            "패턴/샘플 제작" + (" (보유 패턴으로 샘플 제작)" if has_pattern else ""),
            "원단 발주" + (" (보유 원단 입고·검수로 대체)" if has_fabric else ""),
            "재단",
            *extra_steps,
            "봉제",
        ]
        summary = (
            f"{qty}장 소량이고 {'패턴' if has_pattern else '원단'}을 보유하고 있어 한 번에 맡기는 프로모션 업체보다 "
            "샘플실에서 샘플을 확정한 뒤 소량 봉제 공장으로 바로 진행하는 편이 빠르고 저렴합니다."
        )
        warnings = ["100장 미만 소량 봉제는 공장마다 수용 여부가 다르니 '소량 가능' 여부를 첫 질문으로 확인하세요."]
        warnings.append(
            "보유 패턴은 사이즈별 확대·축소(그레이딩)와 바느질 여유분(시접) 포함 여부를 공장에 미리 알려주세요."
            if has_pattern
            else "패턴이 없으므로 샘플실에 패턴과 샘플을 함께 의뢰하는 것이 가장 빠릅니다."
        )
        if specialty:
            warnings.append(f"{_join(specialty)}은(는) 보통 재단물 상태에서 진행하므로 재단 → {_join(specialty)} → 봉제 순으로 일정을 잡으세요.")
        warnings.append(
            "원단은 세탁 수축과 재단 시 버려지는 원단 여유분(로스)을 감안해 필요량보다 5~10% 여유 있게 준비하세요."
            if has_fabric
            else "원단·부자재 대신 구매(사입 대행) 가능 여부와 대행 수수료를 확인하세요."
        )
        process_param = "봉제"
    # ------------------------------------------------------------------ A
    else:
        route_code, route_name = "A", ROUTE_A
        biz = "프로모션"
        steps = ["기획/작업지시서 정리", "프로모션 업체 상담(원단·패턴·봉제 한 번에 진행)", "샘플 확인", "본생산"]
        owned = [n for n, v in (("패턴", has_pattern), ("원단", has_fabric)) if v]
        summary = (
            f"{'처음 제작하는 경우로, ' if not owned else ''}원단 수배부터 패턴·샘플·봉제까지 한 번에 맡길 수 있는 "
            f"프로모션 업체에 일괄 의뢰하는 것을 추천합니다(예상 {qty}장)."
        )
        if owned:
            summary += f" 보유한 {'·'.join(owned)}을(를) 제공하면 해당 공정 비용을 줄일 수 있습니다."
        if specialty:
            summary += f" 추가 공정({_join(specialty)})은 프로모션 업체가 협력 업체를 통해 함께 진행하는지 상담 시 확인하세요."
        warnings = []
        if qty < PROMO_MIN_WARN:
            warnings.append(
                "프로모션 업체는 보통 품목당 100~300장 이상을 선호하므로 소량 가능 프로모션 업체 또는 샘플실 병행 검토가 필요합니다."
            )
        elif qty < SMALL_BATCH:
            warnings.append(f"{qty}장은 프로모션 기준 소량이라 장당 단가가 높게 책정될 수 있습니다. 상담 시 최소 제작 수량(MOQ)부터 확인하세요.")
        warnings.append("작업지시서(옷 그림 도식화·사이즈 치수·원단/컬러·부자재·라벨 위치)가 구체적일수록 견적과 샘플 오차가 줄어듭니다.")
        if specialty:
            warnings.append(PROCESS_WARNINGS[specialty[0]])
        warnings.append("샘플비·패턴(옷 설계도)비는 본생산 단가와 별도로 청구되는 경우가 많으니 샘플 비용과 수정 횟수를 미리 확인하세요.")
        process_param = ""
        additional_searches = []

    return {
        "route_code": route_code,
        "route_name": route_name,
        "summary": summary,
        "process_steps": steps,
        "beginner_warnings": _clip(warnings),
        "recommended_search_params": {
            "biz_type": biz,
            "item": item_tag,
            "process": process_param,
        },
        "additional_search_params": additional_searches,
        "diagnosis_inputs": {
            "item": item,
            "item_tags": item_tags,
            "quantity": qty,
            "has_pattern": has_pattern,
            "has_fabric": has_fabric,
            "extra_processes": extra_processes,
            "extra_process_tags": proc_tags,
        },
        "input_notes": input_notes,
    }
