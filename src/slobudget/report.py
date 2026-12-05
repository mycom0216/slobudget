"""계산 결과 dict -> 마크다운/JSON. Decimal은 지수 표기 없이 문자열로 출력한다."""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal


def jsonable(obj):
    if isinstance(obj, Decimal):
        # 계산 값의 십진 정밀도를 float로 다시 떨어뜨리지 않고, 지수 표기가 없는 문자열로 내보낸다. JSON 소비자는 이 필드를 숫자 문자열로 취급해야 한다.
        return format(obj, "f")
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return obj


def to_json(result: dict) -> str:
    return json.dumps(jsonable(result), ensure_ascii=False, indent=2)


def _f(value) -> str:
    return "-" if value is None else format(value, "f") if isinstance(value, Decimal) else str(value)


_STATE_KO = {"FIRING": "발화", "OK": "정상", "INSUFFICIENT_DATA": "데이터 부족"}


def to_markdown(result: dict) -> str:
    s, d, b, f = result["slo"], result["data"], result["budget"], result["forecast"]
    mode_ko = "요청 기반" if s["mode"] == "request" else "시간 기반(다운타임)"
    unit_ko = "요청" if b["unit"] == "requests" else "분"
    lines = [
        f"# SLO 에러 버짓 리포트 — {s['name']}",
        "",
        "| 항목 | 값 |",
        "|---|---|",
        f"| 종합 상태 | **{result['status']}** |",
        f"| 방식 | {mode_ko} |",
        f"| 목표 | {s['target_percent']}% / {s['window_days']}일 |",
        f"| 허용 오류율 | {s['allowed_error_rate']} |",
        f"| 기준 시각(as_of) | {s['as_of'].isoformat()} |",
        f"| 윈도우 내 레코드 | {d['records_in_window']}개 (커버리지 {_f(d['coverage_ratio'])}) |",
        "",
        "## 에러 버짓",
        "",
        f"| 총량({unit_ko}) | 소진 | 잔량 | 소진율(%) |",
        "|---|---|---|---|",
        f"| {_f(b['total'])} | {_f(b['consumed'])} | {_f(b['remaining'])} | {_f(b['consumed_percent'])} |",
        "",
        f"시간 환산: 윈도우 전체 버짓 {_f(b['time_equivalent_minutes'])}분 중 "
        f"{_f(b['consumed_minutes_equivalent'])}분 상당을 소진했습니다.",
        "",
        "## 번 레이트",
        "",
        f"윈도우 평균 번 레이트: **{_f(result['burn_rate']['overall'])}** "
        "(1.0이면 윈도우 끝에서 정확히 버짓이 바닥남)",
        "",
        "| 긴 윈도우(시간) | 짧은 윈도우(분) | 임계값 | 심각도 | 긴 번 레이트 | 짧은 번 레이트 | 상태 |",
        "|---|---|---|---|---|---|---|",
    ]
    for a in result["alerts"]:
        lines.append(
            f"| {a['long_hours']} | {_f(a['short_minutes'])} | {a['threshold']} | {a['severity']} | "
            f"{_f(a['burn_rate_long'])} | {_f(a['burn_rate_short'])} | "
            f"{_STATE_KO[a['state']]}{'' if a['window_covered'] or a['state'] == 'INSUFFICIENT_DATA' else ' (윈도우 미충족)'} |")
    if not result["alerts"]:
        lines.append("| - | - | - | - | - | - | 경고 규칙 없음 |")
    lines += ["", "## 소진 예측", ""]
    if f["state"] == "EXHAUSTED":
        lines.append("- 에러 버짓을 이미 모두 소진했습니다.")
    elif f["state"] == "WITHIN_BUDGET":
        lines.append("- 현재 속도(번 레이트 1.0 이하)로는 윈도우 안에 버짓이 소진되지 않습니다.")
    else:
        lines.append(f"- 현재 속도면 약 {_f(f['days_until_exhaustion'])}일 뒤 "
                     f"({f['exhaustion_time'].isoformat()}) 소진됩니다.")
    lines += [
        "",
        "## 가정과 한계",
        "",
        "- 윈도우에는 as_of - 윈도우 길이 이상, as_of 미만에 시작한 레코드를 통째로 포함합니다(레코드 경계 비례 배분 없음).",
    ]
    if d["budget_projected"]:
        lines.append("- 관측 구간이 윈도우보다 짧아, 요청 기반 버짓은 관측 트래픽이 윈도우 끝까지 같은 속도로 이어진다고 "
                     "가정한 추정값입니다.")
    lines.append("- 짧은 윈도우는 긴 윈도우의 1/12이며, 그 안에 레코드가 없으면 가장 최근 레코드 1개를 씁니다.")
    return "\n".join(lines) + "\n"
