def test_ten_minutes_is_the_minimum():
    from refapp.config import load
    assert load().min_duration == 10
