"""SQLite repository: read-only access, deterministic search with staged fallback."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import domain

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "manufacturers.db"
MAX_LIMIT = 5

LIST_COLUMNS = (
    "id",
    "name",
    "biz_type",
    "processes",
    "items",
    "address",
    "phone",
    "moq_note",
    "kakao_map_url",
)
DETAIL_COLUMNS = (
    "id",
    "name",
    "biz_type",
    "processes",
    "items",
    "sigungu",
    "dong",
    "address",
    "lat",
    "lng",
    "phone",
    "status",
    "beginner_friendly",
    "moq_note",
    "designer_available",
    "kakao_map_url",
    "source",
)
SOURCE_DESCRIPTIONS = {
    "factory_registry.csv": "공장등록현황(한국산업단지공단 팩토리온, 공공데이터)",
    "sangga_seoul.csv": "서울시 상가(상권)정보(소상공인시장진흥공단, 공공데이터)",
}
PHONE_MISSING = "미등록(카카오맵 링크에서 확인)"


def db_path() -> Path:
    return Path(os.environ.get("DB_PATH") or DEFAULT_DB_PATH)


def connect() -> sqlite3.Connection:
    path = db_path()
    if not path.exists():
        raise FileNotFoundError(f"DB 파일을 찾을 수 없습니다: {path}")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def count_manufacturers() -> int:
    with closing(connect()) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM manufacturers").fetchone()[0])


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _row_to_list_item(row: sqlite3.Row) -> dict[str, Any]:
    item = {col: row[col] for col in LIST_COLUMNS}
    item["phone"] = item["phone"] or PHONE_MISSING
    return item


# ---------------------------------------------------------------------------
# Query building
# ---------------------------------------------------------------------------
class _Criteria:
    """Mutable search criteria used during staged fallback."""

    def __init__(
        self,
        region_groups: list[list[str]],
        item_tags: list[str],
        item_raw: str,
        process_tags: list[str],
        process_raw: str,
        biz_types: list[str],
    ) -> None:
        self.region_groups = region_groups
        self.region_sigungu: list[str] = []  # set after dong -> sigungu relaxation
        self.region_enabled = bool(region_groups)
        self.item_tags = item_tags
        self.item_raw = item_raw
        self.item_enabled = bool(item_tags or item_raw)
        self.process_tags = process_tags
        self.process_raw = process_raw
        self.process_enabled = bool(process_tags or process_raw)
        self.biz_types = biz_types

    def where(self) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if self.region_enabled:
            if self.region_sigungu:
                clauses.append("sigungu IN (%s)" % ",".join("?" * len(self.region_sigungu)))
                params.extend(self.region_sigungu)
            else:
                for group in self.region_groups:
                    ors = []
                    for term in group:
                        ors.append(
                            "(sigungu LIKE ? ESCAPE '\\' OR dong LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\')"
                        )
                        params.extend([_like(term)] * 3)
                    clauses.append("(" + " OR ".join(ors) + ")")
        if self.item_enabled:
            terms = self.item_tags or [self.item_raw]
            clauses.append("(" + " OR ".join("items LIKE ? ESCAPE '\\'" for _ in terms) + ")")
            params.extend(_like(t) for t in terms)
        if self.process_enabled:
            terms = self.process_tags or [self.process_raw]
            clauses.append("(" + " OR ".join("processes LIKE ? ESCAPE '\\'" for _ in terms) + ")")
            params.extend(_like(t) for t in terms)
        if self.biz_types:
            clauses.append("biz_type IN (%s)" % ",".join("?" * len(self.biz_types)))
            params.extend(self.biz_types)
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _run(conn: sqlite3.Connection, crit: _Criteria, order_by: str, limit: int) -> tuple[int, list[dict[str, Any]]]:
    where, params = crit.where()
    total = int(conn.execute(f"SELECT COUNT(*) FROM manufacturers{where}", params).fetchone()[0])
    if total == 0:
        return 0, []
    cols = ", ".join(LIST_COLUMNS)
    rows = conn.execute(
        f"SELECT {cols} FROM manufacturers{where} ORDER BY {order_by} LIMIT ?",
        [*params, limit],
    ).fetchall()
    return total, [_row_to_list_item(r) for r in rows]


def _sigungu_for_region(conn: sqlite3.Connection, groups: list[list[str]]) -> list[str]:
    """Find the 자치구(sigungu) values that contain the given dong/address terms."""
    terms = [t for g in groups for t in g]
    if not terms:
        return []
    ors = " OR ".join("(dong LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\' OR sigungu LIKE ? ESCAPE '\\')" for _ in terms)
    params: list[Any] = []
    for t in terms:
        params.extend([_like(t)] * 3)
    rows = conn.execute(
        f"SELECT DISTINCT sigungu FROM manufacturers WHERE sigungu IS NOT NULL AND ({ors}) ORDER BY sigungu ASC",
        params,
    ).fetchall()
    return [r[0] for r in rows]


def search(
    region: str = "",
    item: str = "",
    process: str = "",
    biz_type: str = "",
    is_beginner: bool = True,
    limit: int = MAX_LIMIT,
) -> dict[str, Any]:
    """Deterministic search with staged fallback. See ``server.search_manufacturers``."""
    effective_limit = max(1, min(int(limit or MAX_LIMIT), MAX_LIMIT))
    input_warnings: list[str] = []

    region_groups = domain.region_term_groups(region)
    item_tags = domain.normalize_item(item)
    item_raw = (item or "").strip() if not item_tags else ""
    process_tags = domain.normalize_processes(process)
    process_raw = (process or "").strip() if not process_tags else ""
    biz = domain.normalize_biz_type(biz_type)
    if biz.unknown:
        input_warnings.append(
            f"알 수 없는 biz_type {biz.unknown} 는 무시했습니다. 사용 가능 값: {list(domain.BIZ_TYPES)}"
        )
    if int(limit or 0) > MAX_LIMIT:
        input_warnings.append(f"limit은 최대 {MAX_LIMIT}건으로 제한됩니다.")

    # 정렬: 초보자 모드면 초보자 친화 업체 우선, 그 외 id 순 (항상 결정론적)
    order_by = "beginner_friendly DESC, id ASC" if is_beginner else "id ASC"

    crit = _Criteria(region_groups, item_tags, item_raw, process_tags, process_raw, list(biz.values))
    relaxations: list[str] = []

    with closing(connect()) as conn:
        total, rows = _run(conn, crit, order_by, effective_limit)

        # ① dong -> sigungu
        if total == 0 and crit.region_enabled:
            sigungus = _sigungu_for_region(conn, region_groups)
            only_sigungu_terms = all(t.endswith("구") for g in region_groups for t in g)
            if sigungus and not only_sigungu_terms:
                crit.region_sigungu = sigungus
                relaxations.append(f"① 지역 범위를 동 단위 → 자치구 단위({', '.join(sigungus)})로 확장")
                total, rows = _run(conn, crit, order_by, effective_limit)
            elif not sigungus:
                # 지역 자체가 DB에 없으면(예: 제주도) 동→구 확장이 무의미하므로 지역을 서울 전체로 넓힘
                relaxations.append(
                    f"① '{region.strip()}' 지역은 DB(서울 소재 의류·잡화 업체)에 없어 지역 조건을 해제하고 서울 전체에서 검색"
                )
                crit.region_enabled = False
                total, rows = _run(conn, crit, order_by, effective_limit)
        # ② biz_type 해제
        if total == 0 and crit.biz_types:
            relaxations.append(f"② 업종(biz_type={'/'.join(crit.biz_types)}) 조건 해제")
            crit.biz_types = []
            total, rows = _run(conn, crit, order_by, effective_limit)
        # ③ process 해제
        if total == 0 and crit.process_enabled:
            relaxations.append(f"③ 공정(process={'/'.join(crit.process_tags) or crit.process_raw}) 조건 해제")
            crit.process_enabled = False
            total, rows = _run(conn, crit, order_by, effective_limit)
        # ④ 품목 상위 카테고리 확장 (티셔츠/후드 -> 의류일반 등)
        if total == 0 and crit.item_enabled and crit.item_tags:
            broader = domain.broaden_item_tags(crit.item_tags)
            if broader != crit.item_tags:
                relaxations.append(f"④ 품목을 상위 카테고리까지 확장({' / '.join(broader)})")
                crit.item_tags = broader
                total, rows = _run(conn, crit, order_by, effective_limit)
        # ⑤ 지역 해제 (서울 전체)
        if total == 0 and crit.region_enabled:
            relaxations.append("⑤ 지역 조건 해제 → 서울 전체에서 대안 후보 검색")
            crit.region_enabled = False
            total, rows = _run(conn, crit, order_by, effective_limit)
        # ⑥ 품목 해제 (최후 수단)
        if total == 0 and crit.item_enabled:
            relaxations.append("⑥ 품목 조건 해제(최후 수단)")
            crit.item_enabled = False
            total, rows = _run(conn, crit, order_by, effective_limit)

    fallback_notice = None
    if relaxations:
        fallback_notice = (
            "요청 조건과 정확히 일치하는 업체가 없어 조건을 단계적으로 완화했습니다: "
            + " → ".join(relaxations)
            + (". 아래는 대안 후보입니다." if rows else ". 대안 후보도 찾지 못했습니다.")
        )

    return {
        "search_conditions": {
            "region": region,
            "region_terms": region_groups,
            "item": item,
            "item_tags": item_tags,
            "process": process,
            "process_tags": process_tags,
            "biz_type": list(biz.values),
            "is_beginner": is_beginner,
            "order_by": order_by,
            "limit": effective_limit,
        },
        "input_warnings": input_warnings,
        "fallback_notice": fallback_notice,
        "relaxations_applied": relaxations,
        "total_matched": total,
        "returned": len(rows),
        "manufacturers": rows,
    }


def get_detail(manufacturer_id: int) -> dict[str, Any] | None:
    cols = ", ".join(DETAIL_COLUMNS)
    with closing(connect()) as conn:
        row = conn.execute(f"SELECT {cols} FROM manufacturers WHERE id = ?", (int(manufacturer_id),)).fetchone()
        if row is None:
            lo, hi = conn.execute("SELECT MIN(id), MAX(id) FROM manufacturers").fetchone()
            return {"__missing__": True, "min_id": lo, "max_id": hi}
    return {col: row[col] for col in DETAIL_COLUMNS}
