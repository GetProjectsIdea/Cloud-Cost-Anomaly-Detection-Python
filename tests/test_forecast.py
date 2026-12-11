from datetime import date, timedelta

import pytest

from costwatch.forecast import as_datetime_date, backtest, daily_totals, forecast_month, linear_fit
from conftest import make_series


def days(values, start=date(2026, 11, 1)):
    return {start + timedelta(days=i): float(v) for i, v in enumerate(values)}


def test_runrate_constant_exact():
    fc = forecast_month(days([10] * 10))
    assert fc.mtd == 100 and fc.daily_rate == 10 and fc.projected == 300
    assert fc.days_in_month == 30 and fc.month == "2026-11" and fc.as_of == "2026-11-10"


def test_runrate_uses_lookback():
    fc = forecast_month(days([10] * 7 + [40] * 3), lookback=3)
    assert fc.daily_rate == 40
    assert fc.projected == 190 + 40 * 20


def test_runrate_lookback_longer_than_month():
    fc = forecast_month(days([5, 15]), lookback=7)
    assert fc.daily_rate == 10


def test_trend_exact_on_linear_data():
    vals = [i for i in range(1, 11)]          # 1..10, slope 1
    fc = forecast_month(days(vals), method="trend")
    assert fc.projected == pytest.approx(sum(range(1, 31)))


def test_trend_clamps_negative_future():
    vals = [100 - 10 * i for i in range(10)]   # falling to 10
    fc = forecast_month(days(vals), method="trend")
    assert fc.projected == pytest.approx(sum(vals))


def test_trend_on_last_day_of_month():
    fc = forecast_month(days([10] * 30), method="trend")
    assert fc.projected == 300


def test_partial_last_day_excluded_from_rate():
    fc = forecast_month(days([10] * 9 + [1]), partial_last_day=True)
    assert fc.daily_rate == 10


def test_as_of_mid_data():
    fc = forecast_month(days([10] * 20), as_of=date(2026, 11, 5))
    assert fc.mtd == 50 and fc.projected == 300


def test_missing_days_count_as_zero():
    d = {date(2026, 11, 1): 10.0, date(2026, 11, 3): 10.0}
    fc = forecast_month(d, lookback=3)
    assert fc.mtd == 20 and fc.daily_rate == pytest.approx(6.67, abs=0.01)


def test_previous_month_ignored():
    d = days([1000] * 5, start=date(2026, 10, 27)) | days([10] * 4)
    fc = forecast_month(d, lookback=7)
    assert fc.mtd == 40 and fc.daily_rate == 10


@pytest.mark.parametrize("month,dim", [(date(2026, 2, 10), 28), (date(2028, 2, 10), 29), (date(2026, 12, 10), 31),
                                       (date(2026, 4, 10), 30)])
def test_days_in_month(month, dim):
    fc = forecast_month({month: 1.0})
    assert fc.days_in_month == dim


def test_budget_ok():
    fc = forecast_month(days([10] * 10), budget=1000)
    assert fc.status == "ok" and fc.pct_used == 10 and fc.pct_projected == 30
    assert fc.thresholds_crossed == [] and fc.exhausted_on is None


def test_budget_warning_and_exhaust_date():
    fc = forecast_month(days([10] * 10), budget=250)
    assert fc.status == "warning"
    assert fc.thresholds_forecast == [50, 80, 100] and fc.thresholds_crossed == []
    assert fc.exhausted_on == "2026-11-25"      # 100 + 10 * 15 = 250


def test_budget_exhaust_partial_day_rounds_up():
    fc = forecast_month(days([10] * 10), budget=255)
    assert fc.exhausted_on == "2026-11-26"


def test_budget_over():
    fc = forecast_month(days([10] * 10), budget=90)
    assert fc.status == "over" and fc.exhausted_on == "2026-11-10" and 100 in fc.thresholds_crossed


def test_thresholds_crossed_by_actual():
    fc = forecast_month(days([10] * 10), budget=120)
    assert fc.thresholds_crossed == [50, 80]


def test_custom_thresholds():
    fc = forecast_month(days([10] * 10), budget=1000, thresholds=(5, 25))
    assert fc.thresholds_crossed == [5] and fc.thresholds_forecast == [5, 25]


def test_zero_rate_never_exhausts():
    fc = forecast_month(days([0] * 10), budget=100)
    assert fc.exhausted_on is None and fc.status == "ok"


@pytest.mark.parametrize("kwargs", [dict(method="prophet"), dict(lookback=0), dict(budget=0), dict(budget=-5)])
def test_bad_arguments(kwargs):
    with pytest.raises(ValueError):
        forecast_month(days([1, 2]), **kwargs)


def test_no_data():
    with pytest.raises(ValueError):
        forecast_month({})


def test_linear_fit():
    assert linear_fit([1, 2, 3], [2, 4, 6]) == pytest.approx((2, 0))
    assert linear_fit([1], [5]) == (0.0, 5)
    assert linear_fit([2, 2], [1, 3]) == (0.0, 2)
    with pytest.raises(ValueError):
        linear_fit([], [])


def test_daily_totals_from_hourly_series():
    s = make_series([1.0] * 48)
    d = daily_totals(s)
    assert list(d.values()) == [24.0, 24.0]


def test_daily_totals_of_several_series():
    d = daily_totals([make_series([1.0] * 24), make_series([2.0] * 24, key="aws/a/B")])
    assert list(d.values()) == [72.0]


def test_backtest_constant_month_is_perfect():
    assert backtest(days([10] * 30)) == 0


def test_backtest_detects_error():
    vals = [10] * 15 + [30] * 15
    assert backtest(days(vals)) > 10
    assert backtest(days(vals), method="trend") >= 0


def test_backtest_needs_full_month():
    with pytest.raises(ValueError):
        backtest(days([10] * 10))


def test_backtest_errors():
    with pytest.raises(ValueError):
        backtest({})
    with pytest.raises(ValueError):
        backtest(days([0] * 30))


def test_forecast_to_dict():
    assert forecast_month(days([1] * 3), budget=10).to_dict()["budget"] == 10


@pytest.mark.parametrize("value,expected", [(None, None), ("2026-11-05", date(2026, 11, 5)),
                                            (date(2026, 11, 5), date(2026, 11, 5))])
def test_as_datetime_date(value, expected):
    assert as_datetime_date(value) == expected


def test_as_datetime_date_from_datetime():
    from datetime import datetime
    assert as_datetime_date(datetime(2026, 11, 5, 3)) == date(2026, 11, 5)
