"""V17 리뷰 후속: UNKNOWN 해제 증거, 스레드 중복 전송, 미체결 주문 대조."""
import threading

import pytest

import order_fsm as f
from reconcile import reconcile

SNAP = {"cash_usd": 100.0, "positions": {}}


def sent(j, cid="a"):
    j.create(cid, "AAA", "BUY", 10, 5)
    j.submit(cid)


@pytest.mark.parametrize("act", ["cancel", "reject"])
def test_unknown_needs_broker_evidence(tmp_path, act):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.mark_unknown("a")
        j.create("b", "AAA", "BUY", 10, 5)
        for bad in (None, "", "  "):
            with pytest.raises(f.IllegalTransition):
                getattr(j, act)("a", evidence=bad)
        with pytest.raises(f.IllegalTransition):
            j.submit("b")
        getattr(j, act)("a", evidence="브로커 조회: 접수 없음")
        assert j.submit("b").state == f.SUBMITTING


def test_concurrent_submit_allows_one(tmp_path, monkeypatch):
    with f.OrderJournal(tmp_path / "j") as j:
        j.create("a", "AAA", "BUY", 10, 5)
        real, gate, wins = f._sync, threading.Barrier(2), []

        def slow(fd):
            try:
                gate.wait(timeout=0.3)   # 잠금이 없으면 두 스레드가 여기서 만난다
            except threading.BrokenBarrierError:
                pass
            real(fd)

        monkeypatch.setattr(f, "_sync", slow)

        def go():
            try:
                wins.append(j.submit("a"))
            except f.IllegalTransition:
                pass

        ts = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert len(wins) == 1
    f.OrderJournal(tmp_path / "j").close()


def test_reconcile_open_and_unresolved_orders(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.ack("a", "B1")
        ok = {**SNAP, "open_orders": ["B1"]}
        assert reconcile(SNAP, ok, orders=j.orders())["ok"]

        def kinds(broker, orders):
            return [m["kind"] for m in reconcile(SNAP, broker, orders=orders)["mismatches"]]

        assert kinds({**SNAP, "open_orders": []}, j.orders()) == ["open_order_missing_at_broker"]
        assert kinds({**SNAP, "open_orders": ["B1", "B2"]}, j.orders()) == ["open_order_missing_in_ledger"]
        assert kinds(SNAP, j.orders()) == ["invalid_open_orders"]
        assert kinds(ok, None) == ["open_order_missing_in_ledger"]
        j.mark_unknown("a")
        assert "unresolved_order" in kinds(ok, j.orders())


def test_reconcile_partial_without_broker_id_is_not_ok(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.apply_fill("a", "x", 5, 5)
        r = reconcile(SNAP, {**SNAP, "open_orders": []}, orders=j.orders())
        assert [m["kind"] for m in r["mismatches"]] == ["order_without_broker_id"]


def test_duplicate_ack_does_not_release_unknown(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.reject("a")
        assert j.ack("a", "B1").state == f.UNKNOWN      # 거절 뒤 늦은 접수 응답
        assert j.ack("a", "B1").state == f.UNKNOWN      # 같은 응답의 중복
        j.create("b", "AAA", "BUY", 10, 5)
        with pytest.raises(f.IllegalTransition):
            j.submit("b")
        assert j.ack("a", "B1", evidence="브로커 조회: 미체결").state == f.ACKED
    with f.OrderJournal(tmp_path / "j") as j:            # 재생해도 같은 상태
        assert j.get("a").state == f.ACKED
