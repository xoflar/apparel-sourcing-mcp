"""Business registration status verification module (NTS API ready).

Supports:
1. Checking raw status columns from public datasets (keeps only active/operating records).
2. Optional batch status lookup via the National Tax Service (국세청) Business Registration
   Status API (https://api.odcloud.kr/api/nts-businessman/v1/status) when `NTS_API_KEY`
   is configured in the environment.
3. Deterministic fallback (`영업확인(최신공공데이터)`) when no API key is configured.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, List, Optional, Tuple

NTS_STATUS_ENDPOINT = "https://api.odcloud.kr/api/nts-businessman/v1/status"
DEFAULT_PUBLIC_DATA_STATUS = "영업확인(최신공공데이터)"

ACTIVE_STATUS_KEYWORDS = ("영업", "정상", "운영", "계속사업자")
INACTIVE_STATUS_KEYWORDS = ("폐업", "휴업", "말소", "취소", "직권폐업", "정지")

NTS_CODE_MAP = {
    "01": "영업(국세청확인)",
    "02": "휴업(국세청확인)",
    "03": "폐업(국세청확인)",
}


def normalize_biz_no(biz_no: Optional[str]) -> Optional[str]:
    """Normalize a Korean business registration number to 10 digits, or return None."""
    if not biz_no:
        return None
    digits = re.sub(r"\D", "", str(biz_no))
    if len(digits) == 10:
        return digits
    return None


def is_raw_status_active(raw_status: Optional[str]) -> Tuple[bool, Optional[str]]:
    """Evaluate a dataset's raw operating-status column.

    Returns:
        (is_active, normalized_label)
        If raw_status is empty, returns (True, None).
    """
    if not raw_status or not str(raw_status).strip():
        return True, None

    text = str(raw_status).strip()
    if any(kw in text for kw in INACTIVE_STATUS_KEYWORDS):
        return False, text
    if any(kw in text for kw in ACTIVE_STATUS_KEYWORDS):
        return True, f"영업({text})" if text != "영업" else "영업"
    return True, text


def check_business_statuses(
    biz_nos: Iterable[str],
    api_key: Optional[str] = None,
    batch_size: int = 100,
    timeout: int = 15,
) -> Dict[str, str]:
    """Query NTS business status API in batches of up to 100 registration numbers.

    If `api_key` (or `NTS_API_KEY` env var) is not set, skips external calls and
    returns an empty dict so callers fall back to `DEFAULT_PUBLIC_DATA_STATUS`.
    """
    resolved_key = api_key if api_key is not None else os.environ.get("NTS_API_KEY", "").strip()
    unique_nos = sorted({n for raw in biz_nos if (n := normalize_biz_no(raw))})

    if not unique_nos:
        return {}

    if not resolved_key:
        return {}

    results: Dict[str, str] = {}
    # odcloud serviceKey is often already URL-encoded or plain; handle safely
    if "%" in resolved_key:
        url = f"{NTS_STATUS_ENDPOINT}?serviceKey={resolved_key}"
    else:
        url = f"{NTS_STATUS_ENDPOINT}?serviceKey={urllib.parse.quote(resolved_key, safe='')}"

    for start in range(0, len(unique_nos), batch_size):
        chunk = unique_nos[start : start + batch_size]
        payload = json.dumps({"b_no": chunk}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            print(
                f"[WARN] NTS status API batch ({start}..{start + len(chunk)}) failed: {exc}",
                file=sys.stderr,
            )
            continue

        for item in body.get("data", []):
            b_no = normalize_biz_no(item.get("b_no"))
            if not b_no:
                continue
            code = str(item.get("b_stt_cd") or "").strip()
            results[b_no] = NTS_CODE_MAP.get(code, "상태미확인(국세청)")

    return results


def resolve_record_status(
    raw_status: Optional[str] = None,
    biz_no: Optional[str] = None,
    nts_results: Optional[Dict[str, str]] = None,
) -> Tuple[str, bool]:
    """Resolve final status label and active flag for a single manufacturer record.

    Returns:
        (status_label, is_active)
    """
    active_raw, raw_label = is_raw_status_active(raw_status)
    if not active_raw:
        return raw_label or "폐업", False

    norm_no = normalize_biz_no(biz_no)
    if norm_no and nts_results and norm_no in nts_results:
        nts_status = nts_results[norm_no]
        if nts_status.startswith(("폐업", "휴업")):
            return nts_status, False
        return nts_status, True

    if raw_label:
        return raw_label, True

    return DEFAULT_PUBLIC_DATA_STATUS, True


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check Korean business registration numbers via NTS API."
    )
    parser.add_argument(
        "biz_nos",
        nargs="*",
        help="10-digit business registration numbers (with or without hyphens).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="NTS odcloud API key (defaults to NTS_API_KEY environment variable).",
    )
    args = parser.parse_args()

    if not args.biz_nos:
        print("No business registration numbers provided. Example: 123-45-67890")
        return

    api_key = args.api_key if args.api_key is not None else os.environ.get("NTS_API_KEY", "").strip()
    if not api_key:
        print("NTS_API_KEY not set — skipping API calls and using default status.")
        for b in args.biz_nos:
            status, active = resolve_record_status(biz_no=b)
            print(f"  {b} -> {status} (active={active})")
        return

    results = check_business_statuses(args.biz_nos, api_key=api_key)
    for b in args.biz_nos:
        status, active = resolve_record_status(biz_no=b, nts_results=results)
        print(f"  {b} -> {status} (active={active})")


if __name__ == "__main__":
    main()
