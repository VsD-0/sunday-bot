import main


def test_should_alert_threshold():
    assert main.monitor_should_alert(0) is False
    assert main.monitor_should_alert(1) is False
    assert main.monitor_should_alert(2) is True
    assert main.monitor_should_alert(5) is True
