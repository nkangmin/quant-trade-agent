import execute_order


def test_order_without_positive_limit_price_is_blocked():
    for bad in (None, "", 0, -1, float("nan"), "x"):
        assert execute_order.price_violations([{"ticker": "QQQ", "side": "BUY", "limit_price": bad}])
    assert execute_order.price_violations([{"ticker": "QQQ", "side": "BUY"}])
    assert execute_order.price_violations([{"ticker": "QQQ", "limit_price": "10.5"}]) == []
