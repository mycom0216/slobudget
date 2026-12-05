"""에러 버짓·번 레이트·소진 예측 계산. 모든 계산은 Decimal/정수로 한다(float 미사용).

용어
- 허용 오류율 = (100 - 목표%) / 100
- 번 레이트 = (실제 오류율) / (허용 오류율). 1.0이면 윈도우 끝에서 정확히 버짓이 바닥난다.
- 윈도우 선택 규칙: as_of - 윈도우 길이 <= 레코드 시작 < as_of 인 레코드를 통째로 포함한다.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from .parser import AlertRule, InputError, Record, SloConfig

STATUS_ORDER = ("OK", "WARNING", "CRITICAL", "EXHAUSTED")
MINUTES_PER_DAY = 1440


def q(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


# 마이크로초를 정수에서 Decimal로 변환한다. 접수 시각이 초 경계에 못 미쳐도 정확한 관측 비율로 분모를 계산할 수 있다.
def _seconds(td: timedelta) -> Decimal:
    return Decimal(td.days * 86400 + td.seconds) + Decimal(td.microseconds).scaleb(-6)


def _select(records: list[Record], as_of: datetime, seconds: int) -> list[Record]:
    lo = as_of - timedelta(seconds=seconds)
    return [r for r in records if lo <= r.start < as_of]


def _burn_rate(sel: list[Record], mode: str, allowed: Decimal) -> Decimal:
    # 요청 모드는 요청 실패율을, 시간 모드는 장애 시간의 비율을 분자로 쓴다. 둘 다 허용 오류율로 나누면 같은 burn-rate 의미가 된다.
    if mode == "request":
        total = sum(r.total_requests for r in sel)
        if total == 0:
            return Decimal(0)
        failed = sum(r.failed_requests for r in sel)
        return (Decimal(failed) / Decimal(total)) / allowed
    minutes = sum(r.interval_minutes for r in sel)
    down = sum((r.downtime_minutes for r in sel), Decimal(0))
    return (down / Decimal(minutes)) / allowed


def _eval_alert(records, mode, allowed, as_of, rule: AlertRule) -> dict:
    long_s = int(rule.long_hours * 3600)
    short_s = max(long_s // 12, 1)  # 구글 SRE 워크북: 짧은 윈도우 = 긴 윈도우의 1/12
    base = {
        "long_hours": format(rule.long_hours.normalize(), "f"),
        "short_minutes": q(Decimal(short_s) / 60, 3),
        "threshold": format(rule.threshold.normalize(), "f"),
        "severity": rule.severity,
    }
    sel_long = _select(records, as_of, long_s)
    if not sel_long:
        return {**base, "burn_rate_long": None, "burn_rate_short": None, "firing": False,
                "state": "INSUFFICIENT_DATA", "window_covered": False}
    # 짧은 윈도우에 레코드가 없으면(레코드 간격 > 짧은 윈도우) 가장 최근 레코드 1개를 쓴다.
    sel_short = _select(records, as_of, short_s) or [sel_long[-1]]
    burn_long = _burn_rate(sel_long, mode, allowed)
    burn_short = _burn_rate(sel_short, mode, allowed)
    # 한쪽 구간의 순간 스파이크만으로는 경보를 올리지 않는다. 임계값 비교는 출력 자리수로 반올림하기 전 값으로 수행한다.
    firing = burn_long >= rule.threshold and burn_short >= rule.threshold
    covered = _seconds(as_of - sel_long[0].start) >= long_s
    return {**base, "burn_rate_long": q(burn_long, 4), "burn_rate_short": q(burn_short, 4),
            "firing": firing, "state": "FIRING" if firing else "OK", "window_covered": covered}


def compute(records: list[Record], slo: SloConfig) -> dict:
    if not records:
        raise InputError("레코드가 없습니다")
    with localcontext() as ctx:
        ctx.prec = 50
        return _compute(records, slo)


def _compute(records: list[Record], slo: SloConfig) -> dict:
    mode = records[0].mode
    allowed = (Decimal(100) - slo.target_percent) / Decimal(100)
    as_of = slo.as_of or max(r.end for r in records)
    window_seconds = slo.window_days * 86400
    window_minutes = Decimal(slo.window_days * MINUTES_PER_DAY)
    sel = _select(records, as_of, window_seconds)
    if not sel:
        raise InputError("as_of 기준 윈도우 안에 레코드가 없습니다")

    first_start = sel[0].start
    coverage = min(Decimal(1), _seconds(as_of - first_start) / Decimal(window_seconds))
    equiv_total = window_minutes * allowed  # 윈도우 전체 버짓의 시간 환산(분)

    projected = False
    if mode == "request":
        total = sum(r.total_requests for r in sel)
        failed = sum(r.failed_requests for r in sel)
        window_total = Decimal(total) / coverage  # 관측 구간이 윈도우보다 짧으면 같은 트래픽이 계속된다고 가정
        projected = coverage < 1
        budget_total = window_total * allowed
        consumed = Decimal(failed)
        unit = "requests"
    else:
        budget_total = equiv_total
        consumed = sum((r.downtime_minutes for r in sel), Decimal(0))
        unit = "minutes"
    remaining = budget_total - consumed
    consumed_pct = (consumed / budget_total * 100) if budget_total > 0 else Decimal(0)

    burn = _burn_rate(sel, mode, allowed)
    # 소진 여부를 먼저 확인하고, 아직 남았다면 관측 추세가 허용 속도보다 빠를 때만 소진 시각을 추정한다.
    if consumed_pct >= 100:
        forecast = {"state": "EXHAUSTED", "days_until_exhaustion": None, "exhaustion_time": None}
    elif burn <= 1:
        forecast = {"state": "WITHIN_BUDGET", "days_until_exhaustion": None, "exhaustion_time": None}
    else:
        days = (1 - consumed_pct / 100) * Decimal(slo.window_days) / burn
        forecast = {
            "state": "EXHAUSTS",
            "days_until_exhaustion": q(days, 4),
            "exhaustion_time": as_of + timedelta(seconds=int(days * 86400)),
        }

    alerts = [_eval_alert(records, mode, allowed, as_of, rule) for rule in slo.alerts]
    firing_high = any(a["firing"] and a["severity"] == "HIGH" for a in alerts)
    firing_med = any(a["firing"] and a["severity"] == "MEDIUM" for a in alerts)
    if consumed_pct >= 100:
        status = "EXHAUSTED"
    elif firing_high:
        status = "CRITICAL"
    elif firing_med or forecast["state"] == "EXHAUSTS":
        status = "WARNING"
    else:
        status = "OK"

    return {
        "slo": {
            "name": slo.name,
            "mode": mode,
            "target_percent": format(slo.target_percent.normalize(), "f"),
            "window_days": slo.window_days,
            "allowed_error_rate": format(allowed.normalize(), "f"),
            "as_of": as_of,
        },
        "data": {
            "records_in_window": len(sel),
            "window_start": as_of - timedelta(seconds=window_seconds),
            "first_record_start": first_start,
            "coverage_ratio": q(coverage, 4),
            "budget_projected": projected,
        },
        "budget": {
            "unit": unit,
            "total": q(budget_total, 3),
            "consumed": q(consumed, 3),
            "remaining": q(remaining, 3),
            "consumed_percent": q(consumed_pct, 4),
            "remaining_percent": q(100 - consumed_pct, 4),
            "time_equivalent_minutes": q(equiv_total, 3),
            "consumed_minutes_equivalent": q(equiv_total * consumed_pct / 100, 3),
        },
        "burn_rate": {"overall": q(burn, 4)},
        "forecast": forecast,
        "alerts": alerts,
        "status": status,
    }
