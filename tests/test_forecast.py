import main


def test_forecast_days_zero_pace():
    assert main.forecast_days(0, 500, 0.0) is None


def test_forecast_days_example():
    assert main.forecast_days(453, 500, 1.0) == 47


def test_forecast_days_achieved():
    assert main.forecast_days(500, 500, 1.0) == 0
    assert main.forecast_days(600, 500, 1.0) == 0


def test_forecast_days_rounds_up():
    assert main.forecast_days(0, 10, 0.3) == 34
