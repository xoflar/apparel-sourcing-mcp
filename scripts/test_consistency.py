"""End-to-end consistency test for the apparel-sourcing MCP server (Streamable HTTP).

What it does
  1. Starts the server locally as a subprocess (port 8000, MCP_API_KEY enabled),
     or targets an existing server with --url.
  2. Checks GET /health and that /mcp rejects requests without a valid X-API-Key.
  3. Runs 5 scenarios x 3 runs through a real MCP client session and verifies
       (a) every tool call responds in < 1.0 s
       (b) the 3 runs produce byte-identical outputs (canonical JSON SHA-256)
       (c) scenario-specific expectations (route, fallback, etc.).

Usage
  python scripts/test_consistency.py
  python scripts/test_consistency.py --url https://<service>/mcp --api-key <key>
Exit code 0 = all passed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8000
RUNS = 3
LATENCY_LIMIT_S = 1.0
TEST_API_KEY = "consistency-test-key"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@dataclass
class CallRecord:
    tool: str
    args: dict[str, Any]
    elapsed_s: float
    output: dict[str, Any]


@dataclass
class RunResult:
    calls: list[CallRecord] = field(default_factory=list)

    def fingerprint(self) -> str:
        payload = [{"tool": c.tool, "args": c.args, "output": c.output} for c in self.calls]
        canon = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class Caller:
    def __init__(self, session: ClientSession, record: RunResult) -> None:
        self.session = session
        self.record = record

    async def __call__(self, tool: str, **args: Any) -> dict[str, Any]:
        t0 = time.perf_counter()
        result = await self.session.call_tool(tool, args)
        elapsed = time.perf_counter() - t0
        if result.isError:
            text = " ".join(getattr(c, "text", "") for c in result.content)
            raise AssertionError(f"{tool} returned isError: {text}")
        if result.structuredContent is not None:
            output = result.structuredContent
            if set(output) == {"result"} and isinstance(output["result"], dict):
                output = output["result"]
        else:
            output = json.loads(result.content[0].text)
        self.record.calls.append(CallRecord(tool, args, elapsed, output))
        return output


def start_server(api_key: str) -> tuple[subprocess.Popen, Any]:
    env = {
        **os.environ,
        "MCP_API_KEY": api_key,
        "LOG_LEVEL": "WARNING",
        "UVICORN_LOG_LEVEL": "warning",
    }
    # Use a temporary file instead of subprocess.PIPE to avoid Windows 4KB pipe deadlock
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "apparel_mcp.server:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(DEFAULT_PORT),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
    )
    return proc, stderr_file


def wait_healthy(base: str, timeout_s: float = 30.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base}/health", timeout=2.0)
            if r.status_code == 200:
                return r.json()
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.3)
    raise RuntimeError(f"server did not become healthy: {last_err}")


# ---------------------------------------------------------------------------
# Scenarios (each returns nothing; assertions raise)
# ---------------------------------------------------------------------------
async def scenario_1(call: Caller) -> None:
    """동대문에서 후드티 50장 처음 제작 (패턴·원단 없음, 나염 추가): Tool1 -> Tool2 -> Tool4"""
    d = await call("diagnose_production_route", item="후드티", quantity=50, has_pattern=False, has_fabric=False, extra_processes="나염")
    assert d["route_code"] == "A", d["route_name"]
    assert 2 <= len(d["beginner_warnings"]) <= 3
    p = d["recommended_search_params"]
    s = await call("search_manufacturers", region="동대문", item=p["item"], process=p["process"], biz_type=p["biz_type"], is_beginner=True, limit=5)
    assert s["manufacturers"], "no manufacturers"
    assert len(s["manufacturers"]) <= 5
    target = s["manufacturers"][0]["name"]
    pkg = await call("generate_inquiry_package", biz_type=p["biz_type"], item="후드티", quantity=50, processes="나염", has_pattern=False, has_fabric=False, target_company_name=target)
    assert target in pkg["message_draft"] and "50장" in pkg["message_draft"]
    assert len(pkg["phone_checklist"]) == 5 and len(pkg["prep_guide"]) == 3


async def scenario_2(call: Caller) -> None:
    """성수동 가방 소량 30장 제작 (레퍼런스만 있음): Tool1 -> Tool2 -> Tool4"""
    d = await call("diagnose_production_route", item="가방", quantity=30, has_pattern=False, has_fabric=False, extra_processes="")
    assert d["route_code"] == "D", d["route_name"]
    p = d["recommended_search_params"]
    s = await call("search_manufacturers", region="성수동", item=p["item"], process=p["process"], biz_type=p["biz_type"], is_beginner=True, limit=5)
    assert s["manufacturers"], "no manufacturers"
    assert all("가방" in m["items"] for m in s["manufacturers"]) or s["fallback_notice"]
    pkg = await call("generate_inquiry_package", biz_type=p["biz_type"], item="가방", quantity=30, processes="", has_pattern=False, has_fabric=False, target_company_name="")
    assert "30장" in pkg["message_draft"]


async def scenario_3(call: Caller) -> None:
    """패턴·원단 보유 + 동대문 나염/프린팅 전문 공장만 검색: Tool1 -> Tool2"""
    d = await call("diagnose_production_route", item="티셔츠", quantity=100, has_pattern=True, has_fabric=True, extra_processes="나염/프린팅")
    assert d["route_code"] == "C", d["route_name"]
    p = d["recommended_search_params"]
    assert p["biz_type"] == "공정전문" and p["process"] == "나염/프린팅", p
    s = await call("search_manufacturers", region="동대문", item=p["item"], process=p["process"], biz_type=p["biz_type"], is_beginner=True, limit=10)
    assert s["search_conditions"]["limit"] == 5, "limit must be capped to 5"
    assert s["manufacturers"], "no manufacturers"
    if not s["fallback_notice"]:
        assert all("나염/프린팅" in m["processes"] for m in s["manufacturers"])


async def scenario_4(call: Caller) -> None:
    """모자 프로모션 업체 검색 및 상세 조회: Tool2 -> Tool3"""
    s = await call("search_manufacturers", region="", item="모자", process="", biz_type="프로모션", is_beginner=True, limit=5)
    assert s["manufacturers"], "no manufacturers"
    mid = s["manufacturers"][0]["id"]
    det = await call("get_manufacturer_detail", manufacturer_id=mid)
    assert det["found"] is True and det["manufacturer"]["id"] == mid
    assert det["source"] and det["status"] and det["kakao_map_url"].startswith("https://map.kakao.com/")
    missing = await call("get_manufacturer_detail", manufacturer_id=999999)
    assert missing["found"] is False and missing["error"]


async def scenario_5(call: Caller) -> None:
    """DB에 없는 지역(제주도) -> 예외 없이 fallback 안내 반환"""
    s = await call("search_manufacturers", region="제주도", item="후드티", process="", biz_type="프로모션", is_beginner=True, limit=5)
    assert s["fallback_notice"], "fallback_notice must be set"
    assert s["relaxations_applied"], "relaxations must be listed"
    assert s["manufacturers"], "fallback should still return alternatives"


SCENARIOS: list[tuple[str, Callable[[Caller], Awaitable[None]]]] = [
    ("S1 동대문 후드티 50장 (A→검색→문의)", scenario_1),
    ("S2 성수동 가방 30장 (D→검색→문의)", scenario_2),
    ("S3 동대문 나염/프린팅 전문 (C→검색)", scenario_3),
    ("S4 모자 프로모션 검색→상세", scenario_4),
    ("S5 제주도 fallback", scenario_5),
]


async def run_once(url: str, headers: dict[str, str], fn: Callable[[Caller], Awaitable[None]]) -> RunResult:
    record = RunResult()
    async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(30.0)) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await fn(Caller(session, record))
    return record


async def check_auth(url: str, api_key: str) -> None:
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    }
    hdrs = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=10.0) as http:
        r1 = await http.post(url, json=init, headers=hdrs)
        r2 = await http.post(url, json=init, headers={**hdrs, "X-API-Key": "wrong"})
        r3 = await http.post(url, json=init, headers={**hdrs, "X-API-Key": api_key})
    assert r1.status_code == 401, f"missing key should be 401, got {r1.status_code}"
    assert r2.status_code == 401, f"wrong key should be 401, got {r2.status_code}"
    assert r3.status_code == 200, f"valid key should be 200, got {r3.status_code}: {r3.text[:200]}"


async def main_async(url: str, api_key: str) -> int:
    headers = {"X-API-Key": api_key} if api_key else {}
    failures = 0
    print(f"\n{'Scenario':<38} {'run':>3} {'calls':>5} {'max(s)':>8} {'total(s)':>9}  sha256[:12]")
    print("-" * 86)
    for name, fn in SCENARIOS:
        runs: list[RunResult] = []
        error: str | None = None
        for i in range(RUNS):
            try:
                rr = await run_once(url, headers, fn)
            except Exception as exc:  # noqa: BLE001
                error = f"run {i + 1}: {type(exc).__name__}: {exc}"
                break
            runs.append(rr)
            mx = max(c.elapsed_s for c in rr.calls)
            tot = sum(c.elapsed_s for c in rr.calls)
            print(f"{name:<38} {i + 1:>3} {len(rr.calls):>5} {mx:>8.4f} {tot:>9.4f}  {rr.fingerprint()[:12]}")
        if error is None:
            slow = [(c.tool, round(c.elapsed_s, 4)) for r in runs for c in r.calls if c.elapsed_s >= LATENCY_LIMIT_S]
            fps = {r.fingerprint() for r in runs}
            if slow:
                error = f"latency >= {LATENCY_LIMIT_S}s: {slow}"
            elif len(fps) != 1:
                error = f"outputs differ across runs: {sorted(f[:12] for f in fps)}"
        status = "PASS" if error is None else f"FAIL - {error}"
        failures += error is not None
        print(f"  => {status}  (latency < {LATENCY_LIMIT_S}s, {RUNS} runs identical)\n")
    return failures


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", help="MCP endpoint of an already running server (e.g. https://host/mcp)")
    ap.add_argument("--api-key", default=os.environ.get("MCP_API_KEY", ""), help="X-API-Key for --url")
    args = ap.parse_args()

    proc: subprocess.Popen | None = None
    stderr_file: Any = None
    if args.url:
        url, api_key = args.url.rstrip("/"), args.api_key
        base = url.rsplit("/mcp", 1)[0]
    else:
        port = DEFAULT_PORT
        api_key = TEST_API_KEY
        base, url = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{port}/mcp"
        print(f"[setup] starting local server on {base} (MCP_API_KEY enabled)")
        proc, stderr_file = start_server(api_key)

    try:
        health = wait_healthy(base)
        print(f"[health] {json.dumps(health, ensure_ascii=False)}")
        assert health.get("db") == "connected" and health.get("total_manufacturers", 0) > 0
        if api_key:
            asyncio.run(check_auth(url, api_key))
            print("[auth] missing/wrong X-API-Key -> 401, valid key -> 200 : PASS")
        failures = asyncio.run(main_async(url, api_key))
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if stderr_file is not None:
                if proc.returncode not in (0, 1, -15, 15):
                    stderr_file.seek(0)
                    err = stderr_file.read().decode("utf-8", "replace")
                    if err.strip():
                        print("[server stderr]\n" + err[-3000:])
                stderr_file.close()

    total = len(SCENARIOS)
    print("=" * 86)
    if failures:
        print(f"RESULT: FAIL ({failures}/{total} scenarios failed)")
        return 1
    print(f"RESULT: ALL PASS ({total}/{total} scenarios x {RUNS} runs, every call < {LATENCY_LIMIT_S}s, outputs identical)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
