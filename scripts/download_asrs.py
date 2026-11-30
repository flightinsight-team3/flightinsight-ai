"""Download NASA ASRS reports for a range of months as one CSV file (laptop).

    python scripts/download_asrs.py --start 2024-01 --end 2024-03 --out data/asrs_2024Q1.csv

The output is the file scripts/embed_asrs.py expects. The download itself lives in
functions/etl/asrs.py, which Azure Functions also uses (one month per call, into the Data Lake).
The wizard exports at most 10,000 reports per query, so split longer ranges.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functions"))

from etl.asrs import WizardError, download  # noqa: E402
from etl.asrs_parse import parse_month  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    start, end = month_arg(args.start), month_arg(args.end)
    try:
        csv, total = download(start, end)
    except (WizardError, ValueError) as exc:
        sys.exit(str(exc))
    print(f"ASRS returned {total:,} reports for {start}-{end}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(csv)
    print(f"Saved {len(csv):,} bytes to {args.out}")
    print(f"Next: python scripts/embed_asrs.py {args.out} --parse-only")
    return 0


def month_arg(value: str) -> int:
    month = parse_month(value)
    if month is None:
        sys.exit(f"Not a month: {value!r} (use 2024-01)")
    return month


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--start", required=True, help="first month, e.g. 2024-01")
    parser.add_argument("--end", required=True, help="last month, e.g. 2024-03")
    parser.add_argument(
        "--out", type=Path, required=True, help="CSV path, e.g. data/asrs_2024Q1.csv"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
