from calc import fee


def test_fee_boundary():
    assert fee(10) == 0
    assert fee(11) == 5
