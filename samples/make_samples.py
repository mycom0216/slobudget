"""가짜 샘플 데이터 생성기. 고정 시드와 정수 연산만 쓰므로 재실행 결과가 바이트 단위로 같다.

    python samples/make_samples.py
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEED = 20261202
START = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def generate() -> dict[str, str]:
    """파일명 -> 내용."""
    rng = random.Random(SEED)
    files: dict[str, str] = {}

    # 1) healthy: 30일 시간당 요청 기반, 오류율 평균 약 0.01% (목표 99.9% 대비 여유)
    lines = ["timestamp,interval_minutes,total_requests,failed_requests"]
    for h in range(720):
        total = rng.randint(10000, 20000)
        failed = rng.randint(0, total // 5000)
        lines.append(f"{_ts(START + timedelta(hours=h))},60,{total},{failed}")
    files["healthy.csv"] = "\n".join(lines) + "\n"

    # 2) incident: 30일 시간당 요청 기반, 마지막 6시간에 오류율 3% 장애
    lines = ["timestamp,interval_minutes,total_requests,failed_requests"]
    for h in range(720):
        total = rng.randint(10000, 20000)
        failed = rng.randint(0, total // 4000)
        if h >= 714:
            failed = total * 3 // 100
        lines.append(f"{_ts(START + timedelta(hours=h))},60,{total},{failed}")
    files["incident.csv"] = "\n".join(lines) + "\n"

    # 3) downtime: 14일 시간당 시간 기반(다운타임 분), 4번의 짧은 장애
    outage = {h: rng.randint(7, 9) for h in sorted(rng.sample(range(336), 4))}
    lines = ["timestamp,interval_minutes,downtime_minutes"]
    for h in range(336):
        lines.append(f"{_ts(START + timedelta(hours=h))},60,{outage.get(h, 0)}")
    files["downtime.csv"] = "\n".join(lines) + "\n"

    slo = {"target_percent": 99.9, "window_days": 30}
    for name, title in (("healthy", "결제 API 가용성(정상)"), ("incident", "결제 API 가용성(장애)"),
                        ("downtime", "배치 서비스 가용성(시간 기반)")):
        files[f"slo_{name}.json"] = json.dumps({"name": title, **slo}, ensure_ascii=False, indent=2) + "\n"
    return files


def main() -> None:
    out = Path(__file__).resolve().parent
    for name, content in generate().items():
        (out / name).write_text(content, encoding="utf-8", newline="\n")
        print("wrote", out / name)


if __name__ == "__main__":
    main()
