"""입력(CSV/JSON)과 SLO 설정(JSON) 로더. 모든 수치는 int 또는 Decimal로 읽는다(float 미사용)."""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


class InputError(ValueError):
    """입력/설정 오류. CLI는 종료 코드 2로 처리한다."""


SEVERITIES = ("HIGH", "MEDIUM")
MAX_WINDOW_DAYS = 366
SLO_KEYS = {"name", "target_percent", "window_days", "as_of", "burn_rate_alerts"}
ALERT_KEYS = {"long_hours", "threshold", "severity"}
_INT = re.compile(r"^\d+$")


@dataclass(frozen=True)
class Record:
    start: datetime
    interval_minutes: int
    total_requests: int | None
    failed_requests: int | None
    downtime_minutes: Decimal | None

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.interval_minutes)

    @property
    def mode(self) -> str:
        return "request" if self.total_requests is not None else "time"


@dataclass(frozen=True)
class AlertRule:
    long_hours: Decimal
    threshold: Decimal
    severity: str


@dataclass(frozen=True)
class SloConfig:
    name: str
    target_percent: Decimal
    window_days: int
    as_of: datetime | None
    alerts: tuple[AlertRule, ...]


# 구글 SRE 워크북의 다중 윈도우 번 레이트 경고 표(30일 윈도우 기준 소진율 2%/5%/10%)를 따른다.
#   1시간에 윈도우 버짓의 2%  -> 번 레이트 14.4, 6시간에 5% -> 6, 3일에 10% -> 1
DEFAULT_ALERTS = (
    AlertRule(Decimal("1"), Decimal("14.4"), "HIGH"),
    AlertRule(Decimal("6"), Decimal("6"), "HIGH"),
    AlertRule(Decimal("72"), Decimal("1"), "MEDIUM"),
)


def parse_timestamp(text: str, where: str = "timestamp") -> datetime:
    s = text.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise InputError(f"{where}: ISO 8601 시각이 아닙니다 (값: {text!r})") from None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _present(value) -> bool:
    return value is not None and (not isinstance(value, str) or value.strip() != "")


def _to_int(value, where: str) -> int:
    if isinstance(value, bool):
        raise InputError(f"{where}: 0 이상의 정수여야 합니다 (값: {value!r})")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and _INT.match(value.strip()):
        n = int(value.strip())
    else:
        raise InputError(f"{where}: 0 이상의 정수여야 합니다 (값: {value!r})")
    if n < 0:
        raise InputError(f"{where}: 0 이상의 정수여야 합니다 (값: {value!r})")
    return n


def _to_decimal(value, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise InputError(f"{where}: 숫자여야 합니다 (값: {value!r})")
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        raise InputError(f"{where}: 숫자여야 합니다 (값: {value!r})") from None
    if not d.is_finite():
        raise InputError(f"{where}: 유한한 숫자여야 합니다 (값: {value!r})")
    return d


def build_records(rows) -> list[Record]:
    """행(dict) 목록 -> Record 목록(시작 시각 순). 검증 실패 시 InputError."""
    records: list[Record] = []
    mode = None
    for i, row in enumerate(rows, start=1):
        where = f"{i}번째 행"
        if not isinstance(row, dict):
            raise InputError(f"{where}: 객체(dict) 형태여야 합니다")
        if not _present(row.get("timestamp")):
            raise InputError(f"{where}: timestamp가 없습니다")
        start = parse_timestamp(str(row["timestamp"]), f"{where} timestamp")
        interval = 60
        if _present(row.get("interval_minutes")):
            interval = _to_int(row["interval_minutes"], f"{where} interval_minutes")
        if interval <= 0:
            raise InputError(f"{where}: interval_minutes는 1 이상이어야 합니다")
        has_total = _present(row.get("total_requests"))
        has_failed = _present(row.get("failed_requests"))
        has_down = _present(row.get("downtime_minutes"))
        if has_total and has_down:
            raise InputError(f"{where}: total_requests와 downtime_minutes를 함께 쓸 수 없습니다")
        if has_failed and not has_total:
            raise InputError(f"{where}: failed_requests에는 total_requests가 필요합니다")
        if has_total:
            if not has_failed:
                raise InputError(f"{where}: total_requests에는 failed_requests가 필요합니다")
            total = _to_int(row["total_requests"], f"{where} total_requests")
            failed = _to_int(row["failed_requests"], f"{where} failed_requests")
            if failed > total:
                raise InputError(f"{where}: failed_requests({failed})가 total_requests({total})보다 큽니다")
            rec = Record(start, interval, total, failed, None)
        elif has_down:
            down = _to_decimal(row["downtime_minutes"], f"{where} downtime_minutes")
            if down < 0:
                raise InputError(f"{where}: downtime_minutes는 0 이상이어야 합니다")
            if down > interval:
                raise InputError(f"{where}: downtime_minutes({down})가 interval_minutes({interval})보다 큽니다")
            rec = Record(start, interval, None, None, down)
        else:
            raise InputError(f"{where}: total_requests+failed_requests 또는 downtime_minutes가 필요합니다")
        # 첫 행의 측정 단위가 전체 보고서의 단위를 결정한다. 실패 요청 수와 장애 시간을 한 분모에 억지로 섞지 않도록 이어지는 행도 동일 모드를 강제한다.
        if mode is None:
            mode = rec.mode
        elif mode != rec.mode:
            raise InputError(f"{where}: 요청 기반과 시간 기반 행을 섞을 수 없습니다")
        records.append(rec)
    if not records:
        raise InputError("레코드가 없습니다")
    records.sort(key=lambda r: r.start)
    # 시작 시각 정렬 후 이웃 구간끼리 비교하면 겹치거나 중복된 표본을 찾을 수 있다. 바로 맞닿는 구간은 같은 시간을 두 번 세지 않는다.
    for a, b in zip(records, records[1:]):
        if b.start < a.end:
            raise InputError(
                f"레코드 구간이 겹칩니다(중복 포함): {a.start.isoformat()} ~ {b.start.isoformat()}")
    return records


def _read_text(path: str | Path, what: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        raise InputError(f"{what}을(를) 읽을 수 없습니다: {path} ({e.strerror or e})") from None
    except UnicodeDecodeError:
        raise InputError(f"{what}이(가) UTF-8이 아닙니다: {path}") from None


def load_records(path: str | Path) -> list[Record]:
    text = _read_text(path, "데이터 파일")
    if str(path).lower().endswith(".json"):
        try:
            data = json.loads(text, parse_float=Decimal)
        except json.JSONDecodeError as e:
            raise InputError(f"데이터 JSON 파싱 실패: {e}") from None
        if isinstance(data, dict):
            data = data.get("records")
        if not isinstance(data, list):
            raise InputError('데이터 JSON은 배열이거나 {"records": [...]} 형태여야 합니다')
        return build_records(data)
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames or "timestamp" not in [f.strip() for f in reader.fieldnames]:
        raise InputError("CSV 헤더에 timestamp 열이 필요합니다")
    rows = [{(k or "").strip(): v for k, v in row.items()} for row in reader]
    return build_records(rows)


def load_slo(path: str | Path) -> SloConfig:
    text = _read_text(path, "SLO 설정 파일")
    try:
        data = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as e:
        raise InputError(f"SLO 설정 JSON 파싱 실패: {e}") from None
    return parse_slo(data)


def parse_slo(data) -> SloConfig:
    if not isinstance(data, dict):
        raise InputError("SLO 설정은 JSON 객체여야 합니다")
    unknown = set(data) - SLO_KEYS
    if unknown:
        raise InputError(f"알 수 없는 SLO 설정 키: {sorted(unknown)}")
    if "target_percent" not in data or "window_days" not in data:
        raise InputError("SLO 설정에는 target_percent와 window_days가 필요합니다")
    target = _to_decimal(data["target_percent"], "target_percent")
    if not (Decimal(0) < target < Decimal(100)):
        raise InputError(f"target_percent는 0보다 크고 100보다 작아야 합니다 (값: {data['target_percent']!r})")
    window_days = _to_int(data["window_days"], "window_days")
    if not (1 <= window_days <= MAX_WINDOW_DAYS):
        raise InputError(f"window_days는 1~{MAX_WINDOW_DAYS} 범위여야 합니다 (값: {window_days})")
    name = data.get("name", "SLO")
    if not isinstance(name, str) or not name.strip():
        raise InputError("name은 비어 있지 않은 문자열이어야 합니다")
    as_of = None
    if _present(data.get("as_of")):
        as_of = parse_timestamp(str(data["as_of"]), "as_of")
    if "burn_rate_alerts" in data:
        raw = data["burn_rate_alerts"]
        if not isinstance(raw, list):
            raise InputError("burn_rate_alerts는 배열이어야 합니다")
        alerts = tuple(_parse_alert(a, i) for i, a in enumerate(raw, start=1))
    else:
        alerts = DEFAULT_ALERTS
    return SloConfig(name.strip(), target, window_days, as_of, alerts)


def _parse_alert(raw, index: int) -> AlertRule:
    where = f"burn_rate_alerts[{index}]"
    if not isinstance(raw, dict):
        raise InputError(f"{where}: 객체여야 합니다")
    unknown = set(raw) - ALERT_KEYS
    if unknown:
        raise InputError(f"{where}: 알 수 없는 키 {sorted(unknown)}")
    if "long_hours" not in raw or "threshold" not in raw:
        raise InputError(f"{where}: long_hours와 threshold가 필요합니다")
    hours = _to_decimal(raw["long_hours"], f"{where}.long_hours")
    threshold = _to_decimal(raw["threshold"], f"{where}.threshold")
    if hours <= 0 or threshold <= 0:
        raise InputError(f"{where}: long_hours와 threshold는 0보다 커야 합니다")
    if (hours * 3600) % 1 != 0:
        raise InputError(f"{where}: long_hours는 초 단위로 떨어져야 합니다")
    severity = raw.get("severity", "HIGH")
    if severity not in SEVERITIES:
        raise InputError(f"{where}: severity는 {SEVERITIES} 중 하나여야 합니다 (값: {severity!r})")
    return AlertRule(hours, threshold, severity)
