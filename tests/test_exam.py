import main


def test_exam_grade():
    assert "Отлично" in main.exam_grade(95)
    assert "Хорошо" in main.exam_grade(80)
    assert "Удовлетворительно" in main.exam_grade(65)
    assert "Стоит повторить" in main.exam_grade(40)


def test_exam_percent():
    assert main.exam_percent(15.5, 20) == 78
    assert main.exam_percent(20, 20) == 100
    assert main.exam_percent(0, 20) == 0
    assert main.exam_percent(5, 0) == 0
