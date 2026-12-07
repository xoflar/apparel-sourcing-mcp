"""Inspect all CSV files in data/raw/ for encoding, headers, row counts, and sample rows."""

from __future__ import annotations

import csv
import os
import sys
from pathlib import Path
from typing import Optional

# Ensure UTF-8 console output on Windows
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
CANDIDATE_ENCODINGS = ("utf-8-sig", "utf-8", "cp949", "euc-kr")


def detect_encoding(file_path: Path, sample_bytes: int = 65536) -> Optional[str]:
    """Try candidate encodings on the first chunk of a file."""
    with file_path.open("rb") as f:
        raw = f.read(sample_bytes)

    for enc in CANDIDATE_ENCODINGS:
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue

    # Fallback: try decoding first 50 lines line-by-line (handles chunk cut mid-char)
    for enc in CANDIDATE_ENCODINGS:
        try:
            with file_path.open("r", encoding=enc) as f:
                for _ in range(50):
                    line = f.readline()
                    if not line:
                        break
            return enc
        except UnicodeDecodeError:
            continue

    return None


def inspect_csv(file_path: Path, sample_rows: int = 5) -> None:
    size_mb = file_path.stat().st_size / (1024 * 1024)
    print("=" * 80)
    print(f"File: {file_path.name} ({size_mb:.2f} MB)")

    enc = detect_encoding(file_path)
    print(f"Detected encoding: {enc}")
    if enc is None:
        print("  [ERROR] Could not detect encoding from candidates:", CANDIDATE_ENCODINGS)
        return

    try:
        with file_path.open("r", encoding=enc, errors="replace", newline="") as f:
            reader = csv.reader(f)
            headers = next(reader, None)
            if not headers:
                print("  [WARN] Empty file")
                return

            print(f"Columns ({len(headers)}):")
            for idx, col in enumerate(headers):
                print(f"  [{idx:02d}] {col}")

            print(f"\nSample {sample_rows} rows:")
            rows_shown = 0
            total_rows = 0
            for row in reader:
                total_rows += 1
                if rows_shown < sample_rows:
                    rows_shown += 1
                    print(f"  --- Row {rows_shown} ---")
                    for col, val in zip(headers, row):
                        if val.strip():
                            print(f"    {col}: {val}")
            print(f"\nTotal data rows: {total_rows:,}")
    except Exception as exc:
        print(f"  [ERROR] Failed reading {file_path.name}: {exc}")


def main() -> None:
    if not RAW_DIR.exists():
        print(f"Directory not found: {RAW_DIR}")
        sys.exit(1)

    csv_files = sorted(RAW_DIR.glob("*.csv"))
    if not csv_files:
        print(f"No CSV files found in {RAW_DIR}")
        return

    print(f"Found {len(csv_files)} CSV file(s) in {RAW_DIR}\n")
    for csv_file in csv_files:
        inspect_csv(csv_file, sample_rows=5)
    print("=" * 80)


if __name__ == "__main__":
    main()
