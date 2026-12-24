import itertools
import json
import os
import random
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

import order_fsm as f


@pytest.fixture
def path(tmp_path):
    return tmp_path / "orders.jsonl"


def new(j, cid="a", ticker="AAA", side="BUY", qty=10):
    return j.create(cid, ticker, side, qty, "100.5")


def sent(j, cid="a", **kw):
    new(j, cid, **kw)
    return j.submit(cid)


def test_lifecycle_and_replay(path):
    with f.OrderJournal(path) as j:
        sent(j)
        assert j.ack("a", "B1").state == f.ACKED
        assert j.apply_fill("a", "x1", 4, 100).state == f.PARTIAL
        assert j.apply_fill("a", "x2", 6, 101).state == f.FILLED
        before = j.orders()
    with f.OrderJournal(path) as j:
        assert j.orders() == before


def test_transition_table_is_enforced(path):
    with f.OrderJournal(path) as j:
        new(j)
        for bad in (lambda: j.ack("a", "B"), lambda: j.apply_fill("a", "x", 1, 1), lambda: j.mark_unknown("a")):
            with pytest.raises(f.IllegalTransition):
                bad()
        j.submit("a")
        j.apply_fill("a", "x", 10, 1)
        size = path.stat().st_size
        for bad in (lambda: j.cancel("a"), lambda: j.reject("a"), lambda: j.submit("a"),
                    lambda: j.mark_unknown("a"), lambda: j.apply_fill("a", "y", 1, 1)):
            with pytest.raises(f.IllegalTransition):
                bad()
        assert path.stat().st_size == size      # 거부된 전이는 저널에 남지 않는다
    for state, targets in f.TRANSITIONS.items():
        assert f.NEW not in targets
        assert (f.SUBMITTING in targets) == (state == f.NEW)


def test_idempotent_create_and_single_submit(path):
    with f.OrderJournal(path) as j:
        first = new(j)
        assert new(j) == first
        with pytest.raises(f.OrderError):
            new(j, qty=11)
        j.submit("a")
        assert new(j).state == f.SUBMITTING
        with pytest.raises(f.IllegalTransition):
            j.submit("a")


@pytest.mark.parametrize("qty", [0, -1, "nan", "inf", "abc", None])
def test_bad_numbers_rejected(path, qty):
    with f.OrderJournal(path) as j:
        with pytest.raises(ValueError):
            new(j, qty=qty)
        assert j.orders() == []


def test_crash_while_submitting_is_unknown_and_never_resent(path):
    with f.OrderJournal(path) as j:
        sent(j)
    for _ in range(2):      # 여러 번 재시작해도 같다
        with f.OrderJournal(path) as j:
            assert j.get("a").state == f.UNKNOWN
            assert new(j).state == f.UNKNOWN
            with pytest.raises(f.IllegalTransition):
                j.submit("a")
            new(j, "b")
            with pytest.raises(f.IllegalTransition):      # 새 ID 로 우회한 재전송도 거부
                j.submit("b")
    with f.OrderJournal(path) as j:
        j.cancel("a", evidence="브로커 조회")      # 브로커 증거로 해소
        assert j.submit("b").state == f.SUBMITTING


def test_process_killed_after_submit(path):
    code = ("import sys, os; sys.path.insert(0, sys.argv[1]); import order_fsm as f; j = f.OrderJournal(sys.argv[2]);"
            "j.create('a','AAA','BUY',1,2); j.submit('a'); os._exit(9)")
    scripts = str(Path(f.__file__).parent)
    assert subprocess.run([sys.executable, "-c", code, scripts, str(path)]).returncode == 9
    with f.OrderJournal(path) as j:
        assert j.get("a").state == f.UNKNOWN


@pytest.mark.parametrize("order", sorted(set(itertools.permutations(["ack", "x1", "x2", "ack", "x1"]))))
def test_duplicate_and_out_of_order_events(tmp_path, order):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        for ev in order:
            if ev == "ack":
                j.ack("a", "B1")
            else:
                j.apply_fill("a", ev, {"x1": 4, "x2": 6}[ev], 100)
        o = j.get("a")
        assert (o.state, o.filled_qty, o.broker_order_id, len(o.fills)) == (f.FILLED, Decimal(10), "B1", 2)


def test_late_fill_after_cancel_and_conflicts(path):
    with f.OrderJournal(path) as j:
        sent(j)
        j.ack("a", "B1")
        j.cancel("a")
        o = j.apply_fill("a", "x1", 3, 100)
        assert (o.state, o.filled_qty) == (f.CANCELLED, Decimal(3))
        for bad in (lambda: j.apply_fill("a", "x1", 4, 100), lambda: j.ack("a", "B2"),
                    lambda: j.apply_fill("a", "x2", 8, 100)):
            with pytest.raises(f.OrderError):
                bad()


def scenario(path):
    with f.OrderJournal(path) as j:
        sent(j)
        j.ack("a", "B1")
        j.apply_fill("a", "x1", 4, 100)
        sent(j, "b", ticker="BBB")
        j.reject("b")
        j.apply_fill("a", "x2", 6, 100)
        sent(j, "c", ticker="종목")
    return path.read_bytes()


def test_crash_at_every_byte(tmp_path):
    data = scenario(tmp_path / "full")
    p = tmp_path / "cut"
    for cut in range(len(data) + 1):
        p.write_bytes(data[:cut])
        end = data[:cut].rfind(b"\n") + 1
        records = [json.loads(x) for x in data[:end].splitlines()]
        with f.OrderJournal(p) as j:
            assert j.recovered_tail == (data[end:cut] or None)
            assert all(o.state != f.SUBMITTING for o in j.orders())
            for r in records:
                if r.get("state") == f.SUBMITTING:      # 전송했을 수 있는 주문은 다시 보낼 수 없다
                    with pytest.raises(f.IllegalTransition):
                        j.submit(r["cid"])
            snapshot = j.orders()
        with f.OrderJournal(p) as j:
            assert j.orders() == snapshot and j.recovered_tail is None
        if end != cut:
            assert Path(f"{p}.torn").read_bytes().endswith(data[end:cut] + b"\n")


@pytest.mark.parametrize("mutate", [
    lambda lines: [b"garbage"] + lines[1:],
    lambda lines: lines[:2] + [b""] + lines[2:],
    lambda lines: lines[:1] + lines[2:],                  # 중간 기록 누락
    lambda lines: lines + [lines[-1]],                    # 마지막 줄 중복(순번)
    lambda lines: lines[:-1] + [b"{broken"],              # 개행까지 있는 마지막 줄 손상
    lambda lines: lines[:-1] + [b"\xff\xfe"],
    lambda lines: [b'{"seq":1,"type":"ack","cid":"z","broker_order_id":"B"}'],
])
def test_corrupt_journal_raises_and_is_untouched(tmp_path, mutate):
    lines = scenario(tmp_path / "full").splitlines()
    p = tmp_path / "bad"
    bad = b"".join(x + b"\n" for x in mutate(lines)) + b"torn"
    p.write_bytes(bad)
    with pytest.raises(f.JournalCorrupt):
        f.OrderJournal(p)
    assert p.read_bytes() == bad


@pytest.mark.parametrize("target", ["write", "fsync"])
def test_io_failure_poisons_journal(path, monkeypatch, target):
    j = f.OrderJournal(path)
    new(j)
    real_write = os.write

    def boom(*args):
        if target == "write":
            real_write(args[0], args[1][:5])      # 일부만 쓰고 실패
        raise OSError("disk")

    with monkeypatch.context() as m:
        m.setattr(*((f.os, "write") if target == "write" else (f, "_sync")), boom)
        with pytest.raises(OSError):
            j.submit("a")
    assert j.get("a").state == f.NEW
    with pytest.raises(f.OrderError):
        j.submit("a")
    j.close()
    with f.OrderJournal(path) as j:
        assert j.get("a").state == (f.NEW if target == "write" else f.UNKNOWN)


def test_second_writer_refused(path):
    with f.OrderJournal(path):
        with pytest.raises(BlockingIOError):
            f.OrderJournal(path)


@pytest.mark.parametrize("seed", range(25))
def test_random_chaos_replay_matches_memory(path, seed):
    rng = random.Random(seed)
    j = f.OrderJournal(path)
    submits = {}
    for _ in range(200):
        cid = f"c{rng.randrange(6)}"
        op = rng.choice(["create", "submit", "ack", "fill", "cancel", "reject", "unknown", "restart"])
        if op == "restart":
            expected = {o.client_order_id: f.UNKNOWN if o.state == f.SUBMITTING else o.state for o in j.orders()}
            j.close()
            j = f.OrderJournal(path)
            assert {o.client_order_id: o.state for o in j.orders()} == expected
            continue
        try:
            if op == "create":
                new(j, cid, ticker=f"T{cid}")
            elif op == "submit":
                j.submit(cid)
                submits[cid] = submits.get(cid, 0) + 1
            elif op == "ack":
                j.ack(cid, f"B{cid}")
            elif op == "fill":
                j.apply_fill(cid, f"x{rng.randrange(8)}", 3, 100)
            elif op == "cancel":
                j.cancel(cid)
            elif op == "reject":
                j.reject(cid)
            else:
                j.mark_unknown(cid)
        except f.OrderError:
            pass
        assert all(o.filled_qty <= o.qty for o in j.orders())
    j.close()
    assert all(n == 1 for n in submits.values())


@pytest.mark.parametrize("late", ["ack", "fill"])
def test_late_notice_after_reject_blocks_resubmit(tmp_path, late):
    p = tmp_path / "j"
    with f.OrderJournal(p) as j:
        j.create("a", "SPY", "BUY", 2, 10)
        j.submit("a")
        j.reject("a")
        j.ack("a", "B1") if late == "ack" else j.apply_fill("a", "F1", 1, 10)
        assert j.get("a").state == f.UNKNOWN
        j.create("b", "SPY", "BUY", 1, 10)
        with pytest.raises(f.IllegalTransition):
            j.submit("b")
    with f.OrderJournal(p) as j:
        assert j.get("a").state == f.UNKNOWN
