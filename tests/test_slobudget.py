import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "samples"))

from slobudget.calc import compute, q  # noqa: E402
from slobudget.cli import main  # noqa: E402
from slobudget.parser import (  # noqa: E402
    InputError, build_records, load_records, load_slo, parse_slo, parse_timestamp)
from slobudget.report import to_json, to_markdown  # noqa: E402
import make_samples  # noqa: E402

SAMPLES = ROOT / "samples"
T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def ts(hours):
    return (T0 + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def req_rows(n, total, failed_fn=lambda h: 0):
    return [{"timestamp": ts(h), "total_requests": total, "failed_requests": failed_fn(h)} for h in range(n)]


def slo(target=99.9, days=30, **kw):
    return parse_slo({"target_percent": target, "window_days": days, **kw})


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TestParser(unittest.TestCase):
    def test_timestamp_z_and_naive_and_offset(self):
        self.assertEqual(parse_timestamp("2026-11-01T00:00:00Z"), T0)
        self.assertEqual(parse_timestamp("2026-11-01T00:00:00"), T0)
        self.assertEqual(parse_timestamp("2026-11-01T09:00:00+09:00"), T0)

    def test_bad_timestamp(self):
        with self.assertRaises(InputError):
            parse_timestamp("어제")

    def test_default_interval_is_60(self):
        recs = build_records([{"timestamp": ts(0), "total_requests": "10", "failed_requests": "1"}])
        self.assertEqual(recs[0].interval_minutes, 60)
        self.assertEqual(recs[0].end, T0 + timedelta(hours=1))

    def test_validation_errors(self):
        bad = [
            [{"timestamp": ts(0), "total_requests": 5, "failed_requests": 6}],            # failed > total
            [{"timestamp": ts(0), "total_requests": -1, "failed_requests": 0}],           # 음수
            [{"timestamp": ts(0), "total_requests": "1.5", "failed_requests": 0}],        # 소수
            [{"timestamp": ts(0), "total_requests": 5}],                                  # failed 누락
            [{"timestamp": ts(0), "failed_requests": 1}],                                 # total 누락
            [{"timestamp": ts(0)}],                                                       # 값 없음
            [{"timestamp": ts(0), "downtime_minutes": 61}],                               # 구간 초과
            [{"timestamp": ts(0), "downtime_minutes": -1}],
            [{"timestamp": ts(0), "total_requests": 1, "failed_requests": 0, "downtime_minutes": 1}],
            [{"total_requests": 1, "failed_requests": 0}],                                # timestamp 없음
            [{"timestamp": ts(0), "interval_minutes": 0, "total_requests": 1, "failed_requests": 0}],
            [],
        ]
        for rows in bad:
            with self.subTest(rows=rows):
                with self.assertRaises(InputError):
                    build_records(rows)

    def test_mixed_modes_rejected(self):
        rows = [{"timestamp": ts(0), "total_requests": 1, "failed_requests": 0},
                {"timestamp": ts(1), "downtime_minutes": 1}]
        with self.assertRaises(InputError):
            build_records(rows)

    def test_duplicate_and_overlap_rejected(self):
        dup = [{"timestamp": ts(0), "total_requests": 1, "failed_requests": 0}] * 2
        with self.assertRaises(InputError):
            build_records(dup)
        overlap = [{"timestamp": ts(0), "interval_minutes": 120, "total_requests": 1, "failed_requests": 0},
                   {"timestamp": ts(1), "total_requests": 1, "failed_requests": 0}]
        with self.assertRaises(InputError):
            build_records(overlap)

    def test_records_sorted(self):
        rows = [{"timestamp": ts(2), "total_requests": 1, "failed_requests": 0},
                {"timestamp": ts(0), "total_requests": 1, "failed_requests": 0}]
        self.assertEqual([r.start for r in build_records(rows)], [T0, T0 + timedelta(hours=2)])

    def test_load_csv_and_json_equal(self):
        rows = req_rows(3, 100, lambda h: h)
        with tempfile.TemporaryDirectory() as d:
            jp = Path(d, "a.json")
            jp.write_text(json.dumps({"records": rows}), encoding="utf-8")
            cp = Path(d, "a.csv")
            cp.write_text("timestamp,total_requests,failed_requests\n"
                          + "\n".join(f"{r['timestamp']},{r['total_requests']},{r['failed_requests']}" for r in rows),
                          encoding="utf-8")
            self.assertEqual(load_records(jp), load_records(cp))

    def test_load_missing_file_and_bad_header(self):
        with self.assertRaises(InputError):
            load_records("/no/such/file.csv")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "x.csv")
            p.write_text("a,b\n1,2\n", encoding="utf-8")
            with self.assertRaises(InputError):
                load_records(p)

    def test_slo_validation(self):
        for bad in ({"target_percent": 100, "window_days": 30}, {"target_percent": 0, "window_days": 30},
                    {"target_percent": 99.9, "window_days": 0}, {"target_percent": 99.9, "window_days": 400},
                    {"target_percent": 99.9}, {"target_percent": 99.9, "window_days": 30, "typo": 1},
                    {"target_percent": "abc", "window_days": 30},
                    {"target_percent": 99.9, "window_days": 30.5},
                    {"target_percent": 99.9, "window_days": 30, "burn_rate_alerts": [{"long_hours": 1}]},
                    {"target_percent": 99.9, "window_days": 30,
                     "burn_rate_alerts": [{"long_hours": 1, "threshold": 2, "severity": "LOW"}]},
                    {"target_percent": 99.9, "window_days": 30,
                     "burn_rate_alerts": [{"long_hours": 0, "threshold": 2}]}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    parse_slo(bad)

    def test_json_fields_keep_precision(self):
        with tempfile.TemporaryDirectory() as d:
            records = Path(d, "records.json")
            records.write_text('[{"timestamp": "2026-11-01T00:00:00Z", '
                               '"downtime_minutes": 0.1234567890123456789}]', encoding="utf-8")
            self.assertEqual(load_records(records)[0].downtime_minutes, Decimal("0.1234567890123456789"))
            config = Path(d, "slo.json")
            config.write_text('{"window_days": 1, "target_percent": 99.9999999999999999}', encoding="utf-8")
            self.assertEqual(load_slo(config).target_percent, Decimal("99.9999999999999999"))

    def test_float_target_is_exact_decimal(self):
        cfg = slo(99.9)
        self.assertEqual(cfg.target_percent, Decimal("99.9"))
        self.assertEqual(len(cfg.alerts), 3)  # 기본 경고 3종


class TestKnownBudgets(unittest.TestCase):
    """알려진 에러 버짓 값(분). float이면 어긋나기 쉬운 경계값이다."""

    def budget_minutes(self, target, days):
        rows = [{"timestamp": ts(0), "downtime_minutes": 0}]
        return compute(build_records(rows), slo(target, days, as_of=ts(1)))["budget"]

    def test_known_values(self):
        cases = [(99.9, 30, "43.200"), (99.99, 30, "4.320"), (99.5, 7, "50.400"),
                 (99.0, 30, "432.000"), (99.95, 30, "21.600"), (99.999, 30, "0.432"), (99.9, 1, "1.440")]
        for target, days, expected in cases:
            with self.subTest(target=target, days=days):
                b = self.budget_minutes(target, days)
                self.assertEqual(format(b["total"], "f"), expected)
                self.assertEqual(format(b["time_equivalent_minutes"], "f"), expected)

    def test_allowed_error_rate_string(self):
        r = compute(build_records(req_rows(1, 1000)), slo(99.9, 30, as_of=ts(1)))
        self.assertEqual(r["slo"]["allowed_error_rate"], "0.001")
        self.assertEqual(r["slo"]["target_percent"], "99.9")

    def test_q_rounds_half_up(self):
        self.assertEqual(q(Decimal("0.00005"), 4), Decimal("0.0001"))
        self.assertEqual(q(Decimal("2.5"), 0), Decimal("3"))


class TestRequestBudget(unittest.TestCase):
    def test_subsecond_as_of_does_not_divide_by_zero(self):
        as_of = T0 + timedelta(microseconds=500_000)
        result = compute(build_records(req_rows(1, 10)), slo(99.9, 1, as_of=as_of.isoformat()))
        self.assertEqual(result["budget"]["total"], Decimal("1728.000"))
        self.assertEqual(result["data"]["records_in_window"], 1)

    def test_half_consumed_exactly(self):
        # 720시간 x 10,000 = 7,200,000건, 허용 0.1% = 7,200건, 시간당 5건 실패 = 3,600건 = 50%
        r = compute(build_records(req_rows(720, 10000, lambda h: 5)), slo())
        b = r["budget"]
        self.assertEqual((b["total"], b["consumed"], b["remaining"]), (Decimal("7200.000"), Decimal("3600.000"), Decimal("3600.000")))
        self.assertEqual(b["consumed_percent"], Decimal("50.0000"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("0.5000"))
        self.assertEqual(r["data"]["coverage_ratio"], Decimal("1.0000"))
        self.assertFalse(r["data"]["budget_projected"])
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["forecast"]["state"], "WITHIN_BUDGET")

    def test_exhausted_at_exactly_100_percent(self):
        r = compute(build_records(req_rows(720, 10000, lambda h: 10)), slo())
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("100.0000"))
        self.assertEqual(r["status"], "EXHAUSTED")
        self.assertEqual(r["forecast"]["state"], "EXHAUSTED")

    def test_just_below_100_percent_not_exhausted(self):
        rows = req_rows(720, 10000, lambda h: 10 if h else 9)
        r = compute(build_records(rows), slo())
        self.assertLess(r["budget"]["consumed_percent"], Decimal(100))
        self.assertNotEqual(r["status"], "EXHAUSTED")

    def test_partial_coverage_projects_budget(self):
        # 15일(360시간) 관측: 총 3.6M건, 실패 1,800건 -> 30일로 추정하면 버짓 7,200건의 25%
        r = compute(build_records(req_rows(360, 10000, lambda h: 5)), slo())
        self.assertTrue(r["data"]["budget_projected"])
        self.assertEqual(r["data"]["coverage_ratio"], Decimal("0.5000"))
        self.assertEqual(r["budget"]["total"], Decimal("7200.000"))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("25.0000"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("0.5000"))

    def test_zero_traffic_is_safe(self):
        r = compute(build_records(req_rows(24, 0)), slo(as_of=ts(24)))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("0.0000"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("0.0000"))
        self.assertEqual(r["status"], "OK")

    def test_records_outside_window_ignored(self):
        rows = req_rows(48, 1000, lambda h: 1000 if h < 24 else 0)
        # as_of = 48h, 윈도우 1일 -> 앞의 24시간(전부 실패)은 제외
        r = compute(build_records(rows), slo(99.9, 1))
        self.assertEqual(r["data"]["records_in_window"], 24)
        self.assertEqual(r["budget"]["consumed"], Decimal("0.000"))

    def test_as_of_excludes_future_records(self):
        rows = req_rows(10, 1000, lambda h: 1)
        r = compute(build_records(rows), slo(99.9, 30, as_of=ts(5)))
        self.assertEqual(r["data"]["records_in_window"], 5)

    def test_no_records_in_window_raises(self):
        with self.assertRaises(InputError):
            compute(build_records(req_rows(2, 1000)), slo(99.9, 1, as_of=ts(-100)))


class TestBurnRateAlerts(unittest.TestCase):
    def alerts(self, failed_last, n=720, total=10000):
        rows = req_rows(n, total, lambda h: failed_last if h == n - 1 else 0)
        return compute(build_records(rows), slo())["alerts"]

    def test_boundary_14_4_fires_at_equal(self):
        a = self.alerts(144)[0]  # 마지막 1시간 오류율 1.44% / 0.1% = 14.4 (경계 포함)
        self.assertEqual(a["burn_rate_long"], Decimal("14.4000"))
        self.assertTrue(a["firing"])
        self.assertEqual(a["state"], "FIRING")

    def test_boundary_14_4_does_not_fire_below(self):
        a = self.alerts(143)[0]
        self.assertEqual(a["burn_rate_long"], Decimal("14.3000"))
        self.assertFalse(a["firing"])

    def test_multiwindow_requires_both_windows(self):
        # 6시간 창은 높지만 최근 30분(짧은 창 -> 최근 레코드 1개)이 정상이면 발화하지 않는다.
        rows = req_rows(720, 10000, lambda h: 100 if 714 <= h < 719 else 0)
        a = compute(build_records(rows), slo())["alerts"][1]
        self.assertGreaterEqual(a["burn_rate_long"], Decimal(6))
        self.assertEqual(a["burn_rate_short"], Decimal("0.0000"))
        self.assertFalse(a["firing"])

    def test_short_window_is_one_twelfth(self):
        al = self.alerts(0)
        self.assertEqual([x["short_minutes"] for x in al], [Decimal("5.000"), Decimal("30.000"), Decimal("360.000")])

    def test_window_covered_flag(self):
        al = compute(build_records(req_rows(3, 1000)), slo(as_of=ts(3)))["alerts"]
        self.assertTrue(al[0]["window_covered"])      # 1시간 창
        self.assertFalse(al[1]["window_covered"])     # 6시간 창은 3시간치밖에 없음
        self.assertFalse(al[2]["window_covered"])

    def test_insufficient_data_when_no_record_in_long_window(self):
        rows = [{"timestamp": ts(0), "total_requests": 1000, "failed_requests": 0},
                {"timestamp": ts(10), "interval_minutes": 60, "total_requests": 1000, "failed_requests": 0}]
        cfg = slo(99.9, 30, as_of=ts(11), burn_rate_alerts=[{"long_hours": 0.5, "threshold": 2}])
        # 0.5시간 창: 레코드 start >= as_of-30분 인 것이 없다(마지막 레코드 start는 1시간 전)
        a = compute(build_records(rows), cfg)["alerts"][0]
        self.assertEqual(a["state"], "INSUFFICIENT_DATA")
        self.assertIsNone(a["burn_rate_long"])

    def test_custom_alert_and_fractional_hours(self):
        cfg = slo(burn_rate_alerts=[{"long_hours": 0.5, "threshold": 3, "severity": "MEDIUM"}])
        self.assertEqual(cfg.alerts[0].long_hours, Decimal("0.5"))

    def test_status_critical_and_warning(self):
        crit = compute(build_records(req_rows(720, 10000, lambda h: 144 if h == 719 else 0)), slo())
        self.assertEqual(crit["status"], "CRITICAL")
        # HIGH는 끄고 MEDIUM(72시간, 임계 1)만 발화 -> WARNING
        cfg = slo(burn_rate_alerts=[{"long_hours": 72, "threshold": 1, "severity": "MEDIUM"}])
        warn = compute(build_records(req_rows(720, 10000, lambda h: 20 if h >= 600 else 0)), cfg)
        self.assertEqual(warn["status"], "WARNING")

    def test_no_alert_rules(self):
        r = compute(build_records(req_rows(24, 1000)), slo(burn_rate_alerts=[], as_of=ts(24)))
        self.assertEqual(r["alerts"], [])
        self.assertEqual(r["status"], "OK")


class TestForecast(unittest.TestCase):
    def rows(self, hours, downtime_total_tenths):
        # 시간 기반: 앞쪽 레코드에 0.1분씩 downtime_total_tenths개
        return [{"timestamp": ts(h), "downtime_minutes": "0.1" if h < downtime_total_tenths else "0"}
                for h in range(hours)]

    def test_exact_forecast_5_days(self):
        # 15일 관측, 32.4분 다운타임: 소진 75%, 번 레이트 1.5 -> (1-0.75)*30/1.5 = 5일
        r = compute(build_records(self.rows(360, 324)), slo())
        self.assertEqual(r["budget"]["consumed"], Decimal("32.400"))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("75.0000"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("1.5000"))
        f = r["forecast"]
        self.assertEqual(f["state"], "EXHAUSTS")
        self.assertEqual(f["days_until_exhaustion"], Decimal("5.0000"))
        as_of = parse_timestamp(ts(360))
        self.assertEqual(f["exhaustion_time"], as_of + timedelta(days=5))
        self.assertEqual(r["status"], "WARNING")

    def test_burn_exactly_one_is_within_budget(self):
        # 15일 관측, 21.6분 -> 번 레이트 정확히 1.0, 소진 50%
        r = compute(build_records(self.rows(360, 216)), slo())
        self.assertEqual(r["burn_rate"]["overall"], Decimal("1.0000"))
        self.assertEqual(r["forecast"]["state"], "WITHIN_BUDGET")
        self.assertEqual(r["status"], "OK")

    def test_time_mode_exhausted(self):
        r = compute(build_records(self.rows(720, 432)), slo())  # 30일 전체 관측, 43.2분 = 정확히 100%
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("100.0000"))
        self.assertEqual(r["status"], "EXHAUSTED")
        self.assertIsNone(r["forecast"]["exhaustion_time"])

    def test_time_mode_budget_unit(self):
        r = compute(build_records(self.rows(24, 0)), slo(as_of=ts(24)))
        self.assertEqual(r["budget"]["unit"], "minutes")
        self.assertEqual(r["budget"]["total"], Decimal("43.200"))


class TestReports(unittest.TestCase):
    def result(self):
        return compute(build_records(req_rows(720, 10000, lambda h: 144 if h == 719 else 0)), slo())

    def test_json_roundtrip_and_no_exponent(self):
        text = to_json(self.result())
        data = json.loads(text)
        self.assertEqual(data["status"], "CRITICAL")
        self.assertEqual(data["slo"]["allowed_error_rate"], "0.001")
        self.assertNotIn("E+", text)
        self.assertNotRegex(text, r'"[0-9.]+E-?[0-9]+"')  # 지수 표기 숫자 문자열이 없어야 한다
        self.assertEqual(set(data), {"slo", "data", "budget", "burn_rate", "forecast", "alerts", "status"})

    def test_markdown_sections(self):
        md = to_markdown(self.result())
        for s in ("# SLO 에러 버짓 리포트", "## 에러 버짓", "## 번 레이트", "## 소진 예측", "## 가정과 한계"):
            self.assertIn(s, md)
        self.assertIn("CRITICAL", md)
        self.assertIn("발화", md)

    def test_markdown_projection_note(self):
        r = compute(build_records(req_rows(360, 10000)), slo())
        self.assertIn("추정값", to_markdown(r))


class TestSamples(unittest.TestCase):
    def calc(self, name):
        return compute(load_records(SAMPLES / f"{name}.csv"), load_slo(SAMPLES / f"slo_{name}.json"))

    def test_generator_matches_files_on_disk(self):
        for name, content in make_samples.generate().items():
            with self.subTest(name=name):
                self.assertEqual((SAMPLES / name).read_bytes(), content.encode("utf-8"))

    def test_generator_is_deterministic(self):
        self.assertEqual(make_samples.generate(), make_samples.generate())

    def test_healthy(self):
        r = self.calc("healthy")
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["budget"]["consumed"], Decimal("907.000"))
        self.assertEqual(r["budget"]["total"], Decimal("10829.723"))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("8.3751"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("0.0838"))
        self.assertEqual(r["data"]["records_in_window"], 720)
        self.assertTrue(all(a["state"] == "OK" for a in r["alerts"]))

    def test_incident(self):
        r = self.calc("incident")
        self.assertEqual(r["status"], "CRITICAL")
        self.assertEqual(r["budget"]["consumed"], Decimal("3988.000"))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("36.8319"))
        self.assertTrue(all(a["firing"] for a in r["alerts"]))
        self.assertEqual(r["alerts"][0]["burn_rate_long"], Decimal("29.9453"))

    def test_downtime(self):
        r = self.calc("downtime")
        self.assertEqual(r["status"], "WARNING")
        self.assertEqual(r["slo"]["mode"], "time")
        self.assertEqual(r["budget"]["consumed"], Decimal("33.000"))
        self.assertEqual(r["budget"]["consumed_percent"], Decimal("76.3889"))
        self.assertEqual(r["burn_rate"]["overall"], Decimal("1.6369"))
        self.assertEqual(r["data"]["coverage_ratio"], Decimal("0.4667"))
        self.assertEqual(r["forecast"]["state"], "EXHAUSTS")
        self.assertEqual(r["forecast"]["days_until_exhaustion"], Decimal("4.3273"))
        self.assertEqual(r["forecast"]["exhaustion_time"].isoformat(), "2026-11-19T07:51:16+00:00")
        # 72시간 창은 긴 창만 임계 초과(2.0833), 짧은 창은 0 -> 다중 윈도우 조건으로 발화하지 않음
        a72 = r["alerts"][2]
        self.assertEqual(a72["burn_rate_long"], Decimal("2.0833"))
        self.assertFalse(a72["firing"])


class TestCli(unittest.TestCase):
    def args(self, name, *extra):
        return ["calc", str(SAMPLES / f"{name}.csv"), "--slo", str(SAMPLES / f"slo_{name}.json"), *extra]

    def test_markdown_default_exit_0(self):
        code, out, err = run_cli(self.args("healthy"))
        self.assertEqual(code, 0)
        self.assertIn("## 에러 버짓", out)
        self.assertEqual(err, "")

    def test_json_output(self):
        code, out, _ = run_cli(self.args("incident", "--format", "json"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "CRITICAL")

    def test_fail_on_levels(self):
        self.assertEqual(run_cli(self.args("incident", "--fail-on", "critical"))[0], 1)
        self.assertEqual(run_cli(self.args("incident", "--fail-on", "warning"))[0], 1)
        self.assertEqual(run_cli(self.args("incident", "--fail-on", "exhausted"))[0], 0)
        self.assertEqual(run_cli(self.args("healthy", "--fail-on", "warning"))[0], 0)
        self.assertEqual(run_cli(self.args("downtime", "--fail-on", "warning"))[0], 1)
        self.assertEqual(run_cli(self.args("downtime", "--fail-on", "critical"))[0], 0)

    def test_input_errors_exit_2(self):
        code, out, err = run_cli(["calc", "/no/such.csv", "--slo", str(SAMPLES / "slo_healthy.json")])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("오류", err)
        code, _, _ = run_cli(["calc", str(SAMPLES / "healthy.csv"), "--slo", "/no/such.json"])
        self.assertEqual(code, 2)

    def test_as_of_override(self):
        code, out, _ = run_cli(self.args("healthy", "--format", "json", "--as-of", "2026-11-10T00:00:00Z"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["data"]["records_in_window"], 216)

    def test_bad_as_of_exit_2(self):
        self.assertEqual(run_cli(self.args("healthy", "--as-of", "내일"))[0], 2)

    def test_module_execution(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
        p = subprocess.run([sys.executable, "-m", "slobudget", *self.args("healthy", "--format", "json")],
                           capture_output=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout.decode("utf-8"))["status"], "OK")


if __name__ == "__main__":
    unittest.main()
