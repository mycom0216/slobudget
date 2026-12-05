from __future__ import annotations

import argparse
import dataclasses
import sys

from .calc import STATUS_ORDER, compute
from .parser import InputError, load_records, load_slo, parse_timestamp
from .report import to_json, to_markdown


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="slobudget", description="SLO 에러 버짓 계산기")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calc", help="데이터 파일과 SLO 설정으로 에러 버짓 계산")
    c.add_argument("data", help="데이터 파일(.csv 또는 .json)")
    c.add_argument("--slo", required=True, help="SLO 설정 JSON")
    c.add_argument("--format", choices=["md", "json"], default="md")
    c.add_argument("--fail-on", choices=["none", "warning", "critical", "exhausted"], default="none",
                   help="해당 상태 이상이면 종료 코드 1 (기본 none)")
    c.add_argument("--as-of", default=None, help="기준 시각 ISO 8601(설정 파일의 as_of보다 우선)")
    args = p.parse_args(argv)
    try:
        records = load_records(args.data)
        slo = load_slo(args.slo)
        if args.as_of:
            slo = dataclasses.replace(slo, as_of=parse_timestamp(args.as_of, "--as-of"))
        result = compute(records, slo)
    except InputError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    print(to_json(result) if args.format == "json" else to_markdown(result), end="" if args.format == "md" else "\n")
    # 예산·경보를 보고서로 출력하는 것과 호출자에게 비정상 종료를 알리는 것은 별개다. 설정한 단계의 이상 상태에서만 실패 신호를 보낸다.
    if args.fail_on != "none":
        if STATUS_ORDER.index(result["status"]) >= STATUS_ORDER.index(args.fail_on.upper()):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
