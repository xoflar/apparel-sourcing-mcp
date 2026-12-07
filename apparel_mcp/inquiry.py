"""Tool 4: deterministic inquiry package templates (no LLM)."""

from __future__ import annotations

from typing import Any

from . import domain

SIZE_SPEC_BY_ITEM: dict[str, str] = {
    "가방": "가로·세로·폭(바닥), 손잡이/어깨끈 길이, 내부 포켓 수",
    "모자": "머리둘레, 모자 윗부분(크라운) 깊이, 챙 길이·너비",
    "잡화/액세서리": "가로·세로·두께 등 주요 치수와 사용 부자재 크기",
    "니트": "총장, 가슴단면, 어깨너비, 소매길이, 밑단·소매 밴드(시보리) 폭",
}
DEFAULT_SIZE_SPEC = "총장, 가슴단면, 어깨너비, 소매길이(하의는 허리·엉덩이·밑위·총장)"


def _biz_sentence(biz: str, processes_text: str, has_pattern: bool, has_fabric: bool) -> str:
    if biz == "프로모션":
        return "원단 수배부터 패턴·샘플·봉제까지 한 번에 진행해 주실 수 있는 곳을 찾고 있습니다."
    if biz == "공정전문":
        target = processes_text or "해당 공정"
        return f"{target} 공정만 따로 의뢰드리고 싶습니다."
    if biz == "생산공장":
        if has_pattern and has_fabric:
            return "패턴과 원단은 제가 준비해서 재단·봉제 작업만(임가공) 맡기고 싶습니다."
        return "샘플 확인 후 봉제 생산까지 진행하고 싶습니다."
    return "작업 가능 여부를 여쭙고 싶습니다."


def build_package(
    biz_type: str,
    item: str,
    quantity: int,
    processes: str = "",
    has_pattern: bool = False,
    has_fabric: bool = False,
    target_company_name: str = "",
) -> dict[str, Any]:
    """Build message draft, phone checklist, and prep guide. See ``server.generate_inquiry_package``."""
    biz_values = domain.normalize_biz_type(biz_type).values
    biz = biz_values[0] if biz_values else ""
    qty = int(quantity) if quantity and int(quantity) > 0 else 50
    item_label = (item or "").strip() or "의류"
    item_tags = domain.normalize_item(item_label)
    proc_tags = domain.normalize_processes(processes)
    processes_text = ", ".join(proc_tags) if proc_tags else (processes or "").strip()
    company = (target_company_name or "").strip()

    greeting = f"안녕하세요, {company} 사장님." if company else "안녕하세요, 사장님."
    pattern_line = "보유(파일/실물 전달 가능)" if has_pattern else "없음(패턴 제작 의뢰 희망)"
    fabric_line = "직접 준비 예정" if has_fabric else "미보유(원단·부자재 대신 구매(사입 대행) 희망)"
    process_line = processes_text or ("원단·패턴·샘플·봉제 한 번에 진행" if biz == "프로모션" else "상담 후 결정")

    message_draft = "\n".join(
        [
            greeting,
            f"{item_label} 자체제작을 준비하고 있어 문의드립니다.",
            "",
            f"- 품목: {item_label}",
            f"- 예상 수량: {qty}장",
            f"- 패턴: {pattern_line}",
            f"- 원단/부자재: {fabric_line}",
            f"- 희망 공정: {process_line}",
            "",
            _biz_sentence(biz, processes_text, has_pattern, has_fabric),
            "레퍼런스 사진과 참고 사이즈를 보내드릴 수 있습니다.",
            "위 조건으로 작업이 가능한지, 가능하다면 최소 제작 수량(MOQ)과 대략적인 단가·일정을 알려주시면 감사하겠습니다.",
            "편하신 시간에 통화도 가능합니다. 감사합니다.",
        ]
    )

    phone_checklist = [
        {
            "no": 1,
            "topic": "최소 제작 수량(MOQ)",
            "question": f"최소 몇 장부터 작업 가능하신가요? {qty}장으로 진행할 수 있는지, 컬러·사이즈를 나눠도 되는지 궁금합니다.",
            "why": "최소 제작 수량(MOQ)보다 적으면 단가가 크게 오르거나 작업이 거절되므로 가장 먼저 확인합니다.",
        },
        {
            "no": 2,
            "topic": "샘플 제작 가능 여부 및 비용",
            "question": "샘플 제작이 가능한가요? 샘플비(패턴·옷 설계도 비용 포함 여부), 수정 가능 횟수, 소요 기간은 어떻게 되나요?",
            "why": "샘플 비용은 본생산 단가와 별도인 경우가 많아 총예산에 영향을 줍니다.",
        },
        {
            "no": 3,
            "topic": "원단·부자재 대신 구매(사입 대행) 여부",
            "question": (
                "원단·부자재 대신 구매(사입 대행)가 가능한가요? 대행 수수료와 재단 시 필요한 원단 여유분(로스) 기준은 어떻게 되나요?"
                + (" 제가 원단을 직접 가져갈 경우 한 벌당 필요한 원단 길이(요척)와 입고 방법도 알려주세요." if has_fabric else "")
            ),
            "why": "원단 수배를 누가 하느냐에 따라 견적 구조와 일정이 달라집니다.",
        },
        {
            "no": 4,
            "topic": "예상 납기(제작 기간)",
            "question": "샘플 확정 후 본생산까지 예상 납기(제작 기간)는 얼마나 걸리나요? 지금 시기 작업 물량이 많은 편인가요?",
            "why": "성수기(시즌 직전)에는 제작 일정이 크게 밀리므로 판매 일정과 맞춰야 합니다.",
        },
        {
            "no": 5,
            "topic": "부가세·결제 조건",
            "question": "견적은 부가세(10%) 포함인가요? 선금/잔금 비율과 세금계산서 발행 여부는 어떻게 되나요?",
            "why": "부가세(10%) 포함 여부와 선금 비율에 따라 실제 필요 자금이 달라집니다.",
        },
    ]

    size_spec = SIZE_SPEC_BY_ITEM.get(item_tags[0] if item_tags else "", DEFAULT_SIZE_SPEC)
    prep_guide = [
        {
            "no": 1,
            "material": "레퍼런스 사진",
            "how_to_prepare": "원하는 디자인의 앞·뒤·디테일(넥/소매/로고 위치) 사진을 휴대폰 앨범 한 폴더에 모아 두세요. 원하는 핏과 피하고 싶은 점을 한 줄씩 메모하면 더 좋습니다.",
        },
        {
            "no": 2,
            "material": "참고 기성품 실측 사이즈",
            "how_to_prepare": f"가장 비슷한 기성품을 바닥에 펴고 줄자로 {size_spec}을(를) cm 단위로 재서 사진과 함께 저장하세요.",
        },
        {
            "no": 3,
            "material": "희망 단가 범위",
            "how_to_prepare": f"판매 희망가에서 역산한 장당 목표 제작 단가(최소~최대)와 총예산을 정리하세요. {qty}장 기준으로 말하면 견적 비교가 쉬워집니다.",
        },
    ]

    return {
        "inputs": {
            "biz_type": biz or biz_type,
            "item": item_label,
            "quantity": qty,
            "processes": processes_text,
            "has_pattern": has_pattern,
            "has_fabric": has_fabric,
            "target_company_name": company,
        },
        "message_draft": message_draft,
        "phone_checklist": phone_checklist,
        "prep_guide": prep_guide,
    }
