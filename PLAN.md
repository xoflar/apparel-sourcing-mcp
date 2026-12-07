# apparel-sourcing-mcp 프로젝트 계획

## Phase 1: 데이터 수집·정제 및 SQLite DB 구축
- [x] `data/raw/` CSV 구조 및 인코딩 분석 스크립트 작성 (`scripts/inspect_raw.py`)
- [x] 국세청 사업자 상태조회 API 연동 대비 모듈 분리 (`scripts/check_business_status.py`)
- [x] 서울 의류·잡화 생산공장/프로모션 결정론적 ETL 파이프라인 구현 (`scripts/build_db.py`)
- [x] `data/manufacturers.db` 생성 및 검증 리포트 확인 (1,854건 적재)

## Phase 2: 데이터 품질 보강 (선택)
- [ ] 잔여 비의류 원단 오탐 키워드 정리 (예: `자동차시트원단`) 및 `미분류`(235건) 품목 키워드 보강
- [ ] 카카오 로컬 API 지오코딩으로 좌표 미보유 레코드 보강
- [ ] 국세청 API 키(`NTS_API_KEY`) 발급 시 사업자 상태 일괄 검증 연동

## Phase 3: MCP 서버 구현 및 연동
- [x] SQLite 기반 서울 의류·잡화 공장/프로모션 원격 Streamable HTTP MCP 서버 구현 (`apparel_mcp/`, 도구 4종, `/health`, `X-API-Key` 인증)
- [x] 초보자 가이드 응답·일관성·응답속도 자동 검증 (`scripts/test_consistency.py` 5시나리오 × 3회 통과) 및 배포 파일(`requirements.txt`, `Dockerfile`) 작성
- [x] 카카오 Be My Agent 'Git 소스 빌드' 규격 대응 (`Dockerfile`·`server.py`·`test_consistency.py` 8000 포트 고정 및 `PORT` 환경변수 제거, `.gitignore`/`.dockerignore` DB 포함 설정, 4개 Tool 한국어 스키마 보강 및 8000 포트 5시나리오 × 3회 통과)
- [x] Git 저장소 초기화(`main`) 및 GitHub 원격 저장소 푸시 (`https://github.com/xoflar/apparel-sourcing-mcp.git`)
- [x] 좌표 미보유 업체 `kakao_map_url` 정제 기본 주소 검색 적용, `data/manufacturers.db` 재생성 및 일관성 테스트(5시나리오 × 3회) 통과·푸시
- [x] MCP 1.1 용어 순화('턴키' 제거 및 초보자 설명 보강), `DEFAULT_MOQ_NOTE` 통일, DB 재생성·일관성 검증(5시나리오 × 3회) 통과 및 `main` 푸시 (`6b56e6e`)
- [ ] 카카오 Be My Agent 빌더 Git 소스 빌드 연동 및 문서화
