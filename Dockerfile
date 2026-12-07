# Remote MCP server (Streamable HTTP) — 카카오 Be My Agent Git 소스 빌드 규격 (고정 포트 8000)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/app/data/manufacturers.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY apparel_mcp/ ./apparel_mcp/
COPY data/manufacturers.db ./data/manufacturers.db

RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

EXPOSE 8000

# 내부 포트는 8000으로 고정(PORT 환경변수 미사용). 인증 사용 시 MCP_API_KEY 환경변수로 주입.
CMD ["uvicorn", "apparel_mcp.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
