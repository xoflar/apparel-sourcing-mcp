"""Remote MCP server (Streamable HTTP) for apparel/accessory sourcing beginners.

Run locally:
    python -m apparel_mcp.server            # listens on 0.0.0.0:8000
    uvicorn apparel_mcp.server:create_app --factory --host 0.0.0.0 --port 8000
MCP endpoint: POST/GET  http://<host>:8000/mcp   (Streamable HTTP)
Health check: GET       http://<host>:8000/health

Every tool is 100% deterministic: pure Python rules + SQLite
(``ORDER BY beginner_friendly DESC, id ASC``). No LLM is called anywhere.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from typing import Annotated, Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, diagnosis, inquiry, repository

logger = logging.getLogger("apparel_mcp")

PUBLIC_PATHS = frozenset({"/health"})
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 8000

mcp = FastMCP(
    name="apparel-sourcing-mcp",
    instructions=(
        "서울 의류·잡화 자체제작 초보자를 위한 소싱 도우미입니다. 권장 사용 순서: "
        "1) diagnose_production_route로 생산 경로 진단 → "
        "2) recommended_search_params를 참고해 search_manufacturers로 업체 검색 → "
        "3) get_manufacturer_detail로 업체 상세 정보 확인 → "
        "4) generate_inquiry_package로 문의 문자·통화 체크리스트 생성. "
        "모든 도구는 결정론적이며 동일 입력에 항상 동일한 결과를 반환합니다."
    ),
    host=SERVER_HOST,
    port=SERVER_PORT,
    stateless_http=True,
    json_response=True,
    # 리버스 프록시/게이트웨이 뒤에서 임의 Host 헤더를 허용 (인증은 X-API-Key로 처리)
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool()
def diagnose_production_route(
    item: Annotated[
        str,
        Field(description='제작할 품목 이름 (예: "후드티", "티셔츠", "아우터", "니트", "가방", "모자")'),
    ],
    quantity: Annotated[
        int,
        Field(description="예상 제작 수량(장). 수량을 아직 정하지 않았으면 기본값 50을 사용하세요."),
    ] = 50,
    has_pattern: Annotated[
        bool,
        Field(description="종이 패턴이나 CAD 패턴 파일을 이미 보유하고 있는지 여부"),
    ] = False,
    has_fabric: Annotated[
        bool,
        Field(description="원단과 부자재를 직접 구매·준비할 수 있는지 여부"),
    ] = False,
    extra_processes: Annotated[
        str,
        Field(
            description=(
                '추가 희망 공정 (예: "나염", "자수", "프린팅", "철형"). '
                '"나염만"처럼 단독 의뢰 표현을 넣으면 단일 공정 발주로 판정합니다.'
            )
        ),
    ] = "",
) -> dict[str, Any]:
    """의류·잡화 자체제작 초보자의 현재 상황을 진단해 가장 적합한 생산 경로(Route A~D)를 추천합니다.

    상담을 처음 시작할 때 가장 먼저 호출하세요.
    판정 우선순위(위에서부터 먼저 일치하는 경로 적용):
    - Route D (잡화 특화 생산): 가방·모자·파우치·지갑·벨트 등 잡화 품목인 경우
    - Route C (개별 공정 전문 발주): 패턴과 원단을 모두 보유했거나, 나염·자수·재단·철형 등 단일 공정만 의뢰하려는 경우
    - Route B (샘플실 + 소량 봉제 직진행): 수량이 100장 미만이고 패턴 또는 원단 중 하나를 보유한 경우
    - Route A (원단부터 제작까지 한 번에 맡기는 방식 (프로모션)): 패턴·원단이 모두 없는 등 일괄 진행이 필요한 경우 (50장 미만이면 소량 주의 안내 포함)

    반환 정보에는 추천 경로(route_code, route_name), 요약, 공정 순서, 초보자 주의사항(2~3개),
    search_manufacturers에 바로 사용할 수 있는 추천 검색 조건(recommended_search_params)과
    추가 공정용 보조 검색 조건(additional_search_params)이 포함됩니다.
    """
    return diagnosis.diagnose(item, quantity, has_pattern, has_fabric, extra_processes)


@mcp.tool()
def search_manufacturers(
    region: Annotated[
        str,
        Field(
            description=(
                '희망 지역(자치구·동·주소 일부, 예: "동대문", "성수동", "금천구"). '
                '"동대문" 입력 시 동대문 패션타운 일대(동대문구·신당동·광희동·을지로·창신동)로 자동 확장됩니다.'
            )
        ),
    ] = "",
    item: Annotated[
        str,
        Field(description='제작 품목 (예: "후드티", "가방", "모자" 또는 "티셔츠/후드")'),
    ] = "",
    process: Annotated[
        str,
        Field(description='희망 공정 (예: "나염", "자수", "재단", "철형", "봉제" 또는 "나염/프린팅"). 여러 공정은 쉼표로 구분합니다.'),
    ] = "",
    biz_type: Annotated[
        str,
        Field(description='업체 업종 ("프로모션", "생산공장", "공정전문" 중 선택, 쉼표로 복수 지정 가능)'),
    ] = "",
    is_beginner: Annotated[
        bool,
        Field(description="True면 초보자 친화(프로모션·샘플·토탈생산) 업체를 우선 정렬합니다."),
    ] = True,
    limit: Annotated[
        int,
        Field(description="반환할 최대 업체 수 (1~5건, 5를 초과하면 5건으로 제한)"),
    ] = 5,
) -> dict[str, Any]:
    """서울 의류·잡화 제조업체 데이터베이스에서 조건에 맞는 업체를 검색합니다 (최대 5건 반환).

    diagnose_production_route 결과의 recommended_search_params 값을 참고해 호출하면 정확도가 높습니다.
    조건에 맞는 업체가 0건이면 동→자치구 확장, 업종 해제, 공정 해제, 상위 품목 확장,
    지역 해제(서울 전체), 품목 해제 순서로 조건을 자동 완화해 대안을 찾고,
    적용된 완화 내역을 fallback_notice와 relaxations_applied에 안내합니다.

    반환 정보에는 검색 조건 요약, 입력 경고, 조건 완화 안내, 전체 매칭 수, 반환 건수와
    업체 목록(id, 업체명, 업종, 공정, 품목, 주소, 전화번호, 최소수량 안내, 카카오맵 링크)이 포함됩니다.
    """
    return repository.search(region, item, process, biz_type, is_beginner, limit)


@mcp.tool()
def get_manufacturer_detail(
    manufacturer_id: Annotated[
        int,
        Field(description="search_manufacturers 결과에서 확인한 업체의 고유 ID"),
    ],
) -> dict[str, Any]:
    """업체 고유 ID로 상세 정보(데이터 출처, 영업 상태, 카카오맵 링크, 초보자 상담 팁 등)를 조회합니다.

    search_manufacturers 결과에서 사용자가 관심을 보인 업체의 id를 전달해 상세 정보를 확인할 때 사용하세요.
    해당 ID가 존재하면 전체 업체 정보와 초보자용 상담 팁을 반환하며,
    존재하지 않으면 오류 안내와 함께 조회 가능한 유효 ID 범위를 반환합니다.
    """
    detail = repository.get_detail(manufacturer_id)
    if detail is None or detail.get("__missing__"):
        lo = detail.get("min_id") if detail else None
        hi = detail.get("max_id") if detail else None
        return {
            "found": False,
            "manufacturer_id": manufacturer_id,
            "error": f"ID {manufacturer_id}에 해당하는 업체가 없습니다. search_manufacturers 결과의 id를 사용해 주세요.",
            "valid_id_range": [lo, hi],
        }
    tips = [
        "전화번호가 미등록이면 카카오맵 링크에서 업체 정보·전화번호를 확인하세요.",
        f"최소 제작 수량(MOQ): {detail['moq_note']}",
    ]
    if detail["designer_available"] == "가능":
        tips.append("디자인/패턴 상담이 가능한 업체로 분류되어 초보자 상담에 유리합니다.")
    if detail["beginner_friendly"]:
        tips.append("초보자 친화(프로모션·샘플·토탈생산) 업체로 분류되었습니다.")
    return {
        "found": True,
        "manufacturer": {**detail, "phone": detail["phone"] or repository.PHONE_MISSING},
        "source": detail["source"],
        "source_description": repository.SOURCE_DESCRIPTIONS.get(detail["source"], detail["source"]),
        "status": detail["status"],
        "kakao_map_url": detail["kakao_map_url"],
        "beginner_tips": tips,
    }


@mcp.tool()
def generate_inquiry_package(
    biz_type: Annotated[
        str,
        Field(description='문의할 업체 업종 ("프로모션", "생산공장", "공정전문" 중 하나)'),
    ],
    item: Annotated[
        str,
        Field(description='제작 품목 (예: "후드티", "가방")'),
    ],
    quantity: Annotated[
        int,
        Field(description="예상 제작 수량(장)"),
    ],
    processes: Annotated[
        str,
        Field(description='희망 공정 (예: "나염", "자수"). 특별한 추가 공정이 없으면 비워 두세요.'),
    ] = "",
    has_pattern: Annotated[
        bool,
        Field(description="패턴(종이 또는 CAD 파일) 보유 여부"),
    ] = False,
    has_fabric: Annotated[
        bool,
        Field(description="원단·부자재를 직접 준비할 수 있는지 여부"),
    ] = False,
    target_company_name: Annotated[
        str,
        Field(description="문의할 업체명 (입력하면 문자·카톡 인사말에 업체명을 반영합니다)"),
    ] = "",
) -> dict[str, Any]:
    """업체에 바로 연락할 수 있는 문의 패키지(문자/카카오톡 초안, 통화 체크리스트 5개, 사전 준비 자료 3개)를 생성합니다.

    업체 선정이 끝나고 실제 문의를 준비할 때 호출하세요.
    반환 정보에는 입력 조건, 복사해 바로 보낼 수 있는 문의 문구(message_draft),
    통화 시 꼭 확인할 5가지 질문(phone_checklist: 최소 제작 수량(MOQ)·샘플·원단 대신 구매(사입 대행)·납기·부가세/결제),
    문의 전 미리 챙길 3가지 준비 자료 안내(prep_guide: 레퍼런스 사진·실측 사이즈·희망 단가)가 포함됩니다.
    """
    return inquiry.build_package(
        biz_type, item, quantity, processes, has_pattern, has_fabric, target_company_name
    )


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    try:
        total = repository.count_manufacturers()
    except Exception as exc:  # noqa: BLE001 - report any DB failure
        return JSONResponse(
            {"status": "error", "db": "unavailable", "detail": str(exc), "version": __version__},
            status_code=503,
        )
    return JSONResponse(
        {
            "status": "ok",
            "db": "connected",
            "total_manufacturers": total,
            "auth_required": bool(os.environ.get("MCP_API_KEY", "").strip()),
            "version": __version__,
        }
    )


# ---------------------------------------------------------------------------
# Auth middleware (pure ASGI, streaming-safe)
# ---------------------------------------------------------------------------
class ApiKeyMiddleware:
    """Require ``X-API-Key`` when ``MCP_API_KEY`` is set; allow everything otherwise."""

    def __init__(self, app: ASGIApp, api_key: str) -> None:
        self.app = app
        self.api_key = api_key.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self.api_key or scope["type"] != "http" or scope.get("path") in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        provided = b""
        for name, value in scope.get("headers", []):
            if name == b"x-api-key":
                provided = value
                break
        if not hmac.compare_digest(provided, self.api_key):
            body = json.dumps(
                {"error": "unauthorized", "detail": "유효한 X-API-Key 헤더가 필요합니다."}, ensure_ascii=False
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def create_app() -> ASGIApp:
    """Build the ASGI app: Streamable HTTP MCP at /mcp + /health, wrapped with API-key auth."""
    api_key = os.environ.get("MCP_API_KEY", "").strip()
    app = mcp.streamable_http_app()
    if not api_key:
        logger.warning("MCP_API_KEY is not set: authentication is DISABLED.")
    return ApiKeyMiddleware(app, api_key)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    host = os.environ.get("HOST", SERVER_HOST)
    uvicorn.run(
        create_app(),
        host=host,
        port=SERVER_PORT,
        log_level=os.environ.get("UVICORN_LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
