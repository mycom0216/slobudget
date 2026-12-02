# SloBudget

SLO 에러 버짓 계산기. 시간 구간별 요청 수/실패 수(또는 다운타임 분)와 SLO 목표로 **에러 버짓 소진량·잔량, 번 레이트, 다중 윈도우 번 레이트 경고, 소진 예측**을 계산합니다. 외부 의존성 없음(Python 표준 라이브러리), 계산은 모두 `Decimal`/정수로 합니다.

## 실행

```bash
cd slobudget
set PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"
python -m slobudget calc samples/incident.csv --slo samples/slo_incident.json
python -m slobudget calc samples/downtime.csv --slo samples/slo_downtime.json --format json
python -m slobudget calc samples/incident.csv --slo samples/slo_incident.json --fail-on critical   # 종료 코드 1
python -m unittest discover -s tests
python samples/make_samples.py   # 샘플 재생성(고정 시드)
```

| 옵션 | 설명 |
|---|---|
| `--slo FILE` | SLO 설정 JSON (필수) |
| `--format md\|json` | 출력 형식 (기본 md) |
| `--fail-on none\|warning\|critical\|exhausted` | 해당 상태 이상이면 종료 코드 1 (기본 none) |
| `--as-of ISO8601` | 기준 시각. 설정 파일의 `as_of`보다 우선 |

종료 코드: `0` 정상, `1` `--fail-on` 기준 이상, `2` 입력/설정 오류.

## 입력

- 데이터: `.csv` 또는 `.json`(배열 또는 `{"records": [...]}`). 열: `timestamp`(필수), `interval_minutes`(기본 60), 그리고 `total_requests`+`failed_requests`(요청 기반) 또는 `downtime_minutes`(시간 기반) 중 하나.
- SLO 설정: `{"name": "...", "target_percent": 99.9, "window_days": 30}` (+ 선택 `as_of`, `burn_rate_alerts`).

자세한 필드는 [데이터정의서](docs/06_데이터정의서.md)를 보세요.

## 계산 방식 요약

- 허용 오류율 = (100 − 목표%) / 100. 예: 99.9% → 0.001, 30일 버짓 = 43.2분.
- 번 레이트 = 실제 오류율 / 허용 오류율. 1.0이면 윈도우 끝에서 정확히 소진.
- 다중 윈도우 경고(구글 SRE 워크북 방식): 긴 윈도우와 짧은 윈도우(긴 윈도우의 1/12) **둘 다** 임계값 이상일 때만 발화. 기본 규칙은 1시간/14.4(HIGH), 6시간/6(HIGH), 72시간/1(MEDIUM) — 30일 윈도우 버짓의 2%/5%/10% 소진에 해당합니다.
- 소진 예측: `남은 일수 = (1 − 소진율) × 윈도우일수 / 윈도우 평균 번 레이트`.
- 종합 상태: `EXHAUSTED`(소진율 ≥ 100%) > `CRITICAL`(HIGH 경고 발화) > `WARNING`(MEDIUM 경고 발화 또는 소진 예측) > `OK`.

## 구조

```
src/slobudget/   parser · calc · report · cli
samples/         healthy/incident/downtime.csv, slo_*.json, make_samples.py
tests/           test_slobudget.py (50개)
docs/            요구사항 분석서·명세서, 개발일정표, 포트폴리오, 순서도, 데이터정의서
```

## 한계

- 소진 예측은 **윈도우 평균** 번 레이트 기준이라 최근에 급등한 장애를 반영하지 못합니다(그 용도는 번 레이트 경고). `samples/incident.csv`가 그 예입니다: 상태는 CRITICAL이지만 예측은 "윈도우 안에 소진되지 않음".
- 기본 경고 임계값(14.4/6/1)은 30일 윈도우 기준 값이며, 다른 `window_days`에서는 자동으로 조정하지 않습니다.
- 샘플 데이터는 직접 만든 가짜 데이터이고, 표시된 수치는 샘플 기준의 회귀 확인용입니다.

문서: [요구사항 분석서](docs/01_요구사항분석서.md) · [요구사항 명세서](docs/02_요구사항명세서.md) · [개발일정표](docs/03_개발일정표.md) · [포트폴리오](docs/04_포트폴리오.md) · [순서도](docs/05_순서도.md) · [데이터정의서](docs/06_데이터정의서.md)
