"""충돌에 안전한 주문 상태기계 (아직 주문 경로에 연결하지 않음).

사용 순서: create() -> submit() 이 반환한 '뒤에만' 브로커 전송 -> ack()/apply_fill()/cancel()/reject().

- 저널은 append-only JSONL 이고 한 줄마다 fsync 한 뒤에만 메모리에 반영한다. 한 저널은 한 프로세스만 연다(flock).
- 재시작 때 SUBMITTING 은 접수 여부를 알 수 없으므로 UNKNOWN 으로 바꾼다. 재전송 경로는 없다
  (UNKNOWN 은 브로커 증거로만 풀리고, 같은 종목·방향의 새 전송도 그때까지 거부).
- 마지막 줄 잘림(개행 없이 끝남): 그 기록은 호출자에게 성공을 돌려준 적이 없으므로 버린다.
  원문은 <저널>.torn 에 덧붙여 보존하고 저널을 잘라낸 뒤 `recovered_tail` 로 알린다.
  개행까지 있는 줄이 깨졌거나 순번·전이가 맞지 않으면 JournalCorrupt 이며 빈 상태로 대체하지 않는다.
  줄 경계에서 통째로 사라진 기록은 저널만으로는 알 수 없다(reconcile 로 확인).
- 체결은 누적이 아니라 '건별' 수량이며 fill_id 로 중복을 거른다.
  취소·거부 뒤에 늦게 온 체결은 상태를 둔 채 수량에 더한다.
"""
from __future__ import annotations

import errno
import fcntl
import functools
import json
import os
import threading
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

NEW, SUBMITTING, ACKED, PARTIAL = "NEW", "SUBMITTING", "ACKED", "PARTIAL"
FILLED, CANCELLED, REJECTED, UNKNOWN = "FILLED", "CANCELLED", "REJECTED", "UNKNOWN"

# SUBMITTING 에서 PARTIAL/FILLED/CANCELLED 로 바로 가는 것은 접수 응답보다 통보가 먼저 온 경우다.
TRANSITIONS = {
    NEW: {SUBMITTING, CANCELLED, REJECTED},
    SUBMITTING: {ACKED, PARTIAL, FILLED, CANCELLED, REJECTED, UNKNOWN},
    ACKED: {PARTIAL, FILLED, CANCELLED, REJECTED, UNKNOWN},
    PARTIAL: {PARTIAL, FILLED, CANCELLED, UNKNOWN},
    UNKNOWN: {ACKED, PARTIAL, FILLED, CANCELLED, REJECTED},
    FILLED: set(),
    CANCELLED: set(),
    REJECTED: set(),
}


class OrderError(RuntimeError):
    pass


class IllegalTransition(OrderError):
    pass


class JournalCorrupt(OrderError):
    pass


@dataclass(frozen=True)
class Order:
    client_order_id: str
    ticker: str
    side: str
    qty: Decimal
    limit_price: Decimal
    state: str = NEW
    broker_order_id: str | None = None
    fills: tuple = ()          # ((fill_id, qty, price), ...)

    @property
    def filled_qty(self) -> Decimal:
        return sum((f[1] for f in self.fills), Decimal(0))


def _positive(value) -> Decimal:
    try:
        d = Decimal(str(value))
    except ArithmeticError as e:
        raise ValueError(f"숫자가 아님: {value!r}") from e
    if not d.is_finite() or d <= 0:
        raise ValueError(f"양의 유한수가 아님: {value!r}")
    return d


def _text(value) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"빈 문자열이거나 문자열이 아님: {value!r}")
    return value


def _move(order: Order, state: str, **changes) -> Order:
    if state not in TRANSITIONS[order.state]:
        raise IllegalTransition(f"{order.client_order_id}: {order.state} -> {state} 불가")
    return replace(order, state=state, **changes)


def _reduce(order: Order | None, rec: dict) -> Order:
    """기록 하나를 적용한 새 주문. 실시간 처리와 재생이 같은 규칙을 쓴다."""
    kind = rec["type"]
    if kind == "create":
        if order is not None:
            raise IllegalTransition(f"{order.client_order_id}: 이미 있는 주문")
        side = rec["side"]
        if side not in ("BUY", "SELL"):
            raise ValueError(f"side: {side!r}")
        return Order(_text(rec["cid"]), _text(rec["ticker"]), side, _positive(rec["qty"]), _positive(rec["limit_price"]))
    if order is None:
        raise OrderError(f"없는 주문: {rec.get('cid')}")
    if kind == "fill":
        fill = (_text(rec["fill_id"]), _positive(rec["qty"]), _positive(rec["price"]))
        if any(f[0] == fill[0] for f in order.fills):
            raise OrderError(f"중복 fill_id: {fill[0]}")
        total = order.filled_qty + fill[1]
        if total > order.qty:
            raise IllegalTransition(f"{order.client_order_id}: 초과 체결 {total} > {order.qty}")
        fills = order.fills + (fill,)
        if order.state == CANCELLED:
            return replace(order, fills=fills)
        if order.state == REJECTED:   # 거부로 알았던 주문이 체결됨: 잔량은 결과 불명으로 재전송을 막는다
            return replace(order, fills=fills, state=FILLED if total == order.qty else UNKNOWN)
        return _move(order, FILLED if total == order.qty else PARTIAL, fills=fills)
    if kind == "ack":
        bid = _text(rec["broker_order_id"])
        if order.broker_order_id not in (None, bid):
            raise OrderError(f"{order.client_order_id}: 브로커 주문번호 충돌 {order.broker_order_id} / {bid}")
        if order.state == REJECTED:   # 거부 뒤 접수 응답: 브로커에 살아 있을 수 있다
            return replace(order, broker_order_id=bid, state=UNKNOWN)
        if order.state in (PARTIAL, FILLED, CANCELLED):      # 늦게 온 접수 응답: 번호만 기록
            return replace(order, broker_order_id=bid)
        return _move(order, PARTIAL if order.fills else ACKED, broker_order_id=bid)
    if kind == "state":
        if rec["state"] not in (SUBMITTING, CANCELLED, REJECTED, UNKNOWN):
            raise IllegalTransition(f"직접 지정할 수 없는 상태: {rec['state']}")
        return _move(order, rec["state"])
    raise ValueError(f"알 수 없는 기록: {kind!r}")


def _sync(fd: int) -> None:
    """맥의 fsync 는 디스크 캐시를 비우지 않는다. F_FULLFSYNC 를 쓰고 안 되면 fsync."""
    if hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError as e:
            if e.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOTTY):
                raise   # 진짜 쓰기 실패는 삼키지 않는다
    os.fsync(fd)


def default_journal_path() -> Path:
    """Drive 동기화 밖의 로컬 경로(동기화 도구가 fsync·flock 저널을 바꾸거나 복제하지 않게)."""
    base = os.environ.get("QTA_STATE_DIR") or Path.home() / "Library" / "Application Support" / "quant-trade-agent"
    d = Path(base).expanduser()
    if not d.is_absolute():
        raise ValueError("QTA_STATE_DIR 는 절대 경로여야 합니다")
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / "order_journal.jsonl"


def _locked(method):
    """확인과 기록을 한 덩어리로 묶는다(flock 은 같은 프로세스의 스레드를 막지 못한다)."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return run


class OrderJournal:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.recovered_tail: bytes | None = None
        self._orders: dict[str, Order] = {}
        self._seq = 0
        self._broken = False
        self._fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._sync_dir()
            self._replay()
            for o in list(self._orders.values()):
                if o.state == SUBMITTING:
                    self.mark_unknown(o.client_order_id)
        except BaseException:
            self.close()
            raise

    @_locked
    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- 저장·재생 ----------
    def _sync_dir(self) -> None:
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            _sync(fd)
        finally:
            os.close(fd)

    def _replay(self) -> None:
        data = self.path.read_bytes()
        end = data.rfind(b"\n") + 1
        for n, line in enumerate(data[:end].split(b"\n")[:-1], 1):
            try:
                rec = json.loads(line.decode("utf-8"))
                if rec["seq"] != self._seq + 1:
                    raise ValueError(f"순번 {rec['seq']} (예상 {self._seq + 1})")
                self._orders[rec["cid"]] = _reduce(self._orders.get(rec["cid"]), rec)
            except Exception as e:
                raise JournalCorrupt(f"{self.path}:{n} 저널 손상 ({type(e).__name__}: {e})") from e
            self._seq += 1
        tail = data[end:]
        if tail:      # 앞부분이 모두 정상일 때만 여기에 온다
            torn = os.open(f"{self.path}.torn", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                self._write_all(torn, tail + b"\n")
                _sync(torn)
            finally:
                os.close(torn)
            self._sync_dir()
            os.ftruncate(self._fd, end)
            _sync(self._fd)
            self.recovered_tail = tail

    @staticmethod
    def _write_all(fd: int, data: bytes) -> None:
        while data:
            data = data[os.write(fd, data):]

    def _commit(self, rec: dict) -> Order:
        if self._fd is None or self._broken:
            raise OrderError("저널이 닫혔거나 쓰기에 실패함: 다시 열어 재생해야 한다")
        rec = {"seq": self._seq + 1, **rec}
        order = _reduce(self._orders.get(rec["cid"]), rec)     # 불법 전이는 쓰기 전에 거른다
        try:
            self._write_all(self._fd, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
            _sync(self._fd)
        except BaseException:
            self._broken = True      # 디스크에 남았는지 알 수 없다
            raise
        self._seq += 1
        self._orders[rec["cid"]] = order
        return order

    # ---------- 조회 ----------
    @_locked
    def get(self, cid: str) -> Order:
        try:
            return self._orders[cid]
        except KeyError:
            raise OrderError(f"없는 주문: {cid}") from None

    @_locked
    def orders(self) -> list[Order]:
        return list(self._orders.values())

    @_locked
    def unresolved(self) -> list[Order]:
        return [o for o in self._orders.values() if o.state == UNKNOWN]

    # ---------- 동작 ----------
    @_locked
    def create(self, cid: str, ticker: str, side: str, qty, limit_price) -> Order:
        """멱등: 같은 ID·같은 내용이면 기존 주문을 돌려준다. 내용이 다르면 거부."""
        ticker = ticker.upper().strip() if isinstance(ticker, str) else ticker  # 비문자열은 검증에서 거부
        old = self._orders.get(cid)
        if old:
            if (old.ticker, old.side, old.qty, old.limit_price) != (ticker, side, _positive(qty), _positive(limit_price)):
                raise OrderError(f"같은 client_order_id 에 다른 주문 내용: {cid}")
            return old
        return self._commit({"type": "create", "cid": cid, "ticker": ticker, "side": side,
                             "qty": str(qty), "limit_price": str(limit_price)})

    @_locked
    def submit(self, cid: str) -> Order:
        """NEW 에서 한 번만 성공한다. 성공해야만 전송해도 된다(이미 전송한 주문이면 예외)."""
        order = self.get(cid)
        blocked = [o.client_order_id for o in self.unresolved() if (o.ticker, o.side) == (order.ticker, order.side)]
        if blocked:
            raise IllegalTransition(f"{cid}: 결과를 모르는 같은 종목·방향 주문이 있음 {blocked}")
        return self._commit({"type": "state", "cid": cid, "state": SUBMITTING})

    @_locked
    def ack(self, cid: str, broker_order_id: str, evidence: str | None = None) -> Order:
        order = self.get(cid)
        rec = {"type": "ack", "cid": cid, "broker_order_id": broker_order_id}
        if order.broker_order_id == broker_order_id and order.state != SUBMITTING:
            # 이미 아는 번호의 중복 응답은 새 정보가 아니다: UNKNOWN 은 조회 근거가 있어야 풀린다
            if order.state != UNKNOWN or not isinstance(evidence, str) or not evidence.strip():
                return order
            rec["evidence"] = evidence.strip()
        return self._commit(rec)

    @_locked
    def apply_fill(self, cid: str, fill_id: str, qty, price) -> Order:
        order = self.get(cid)
        for f in order.fills:
            if f[0] == fill_id:
                if (f[1], f[2]) != (_positive(qty), _positive(price)):
                    raise OrderError(f"{cid}: 같은 fill_id 에 다른 체결 내용: {fill_id}")
                return order
        return self._commit({"type": "fill", "cid": cid, "fill_id": fill_id, "qty": str(qty), "price": str(price)})

    def _set(self, cid: str, state: str, evidence: str | None = None) -> Order:
        order = self.get(cid)
        if order.state == state:
            return order
        rec = {"type": "state", "cid": cid, "state": state}
        if order.state == UNKNOWN:      # 결과 불명은 브로커에서 확인한 근거 없이 끝낼 수 없다
            if not isinstance(evidence, str) or not evidence.strip():
                raise IllegalTransition(f"{cid}: UNKNOWN 해제에는 브로커 확인 근거(evidence)가 필요")
            rec["evidence"] = evidence.strip()
        return self._commit(rec)

    @_locked
    def cancel(self, cid: str, evidence: str | None = None) -> Order:
        return self._set(cid, CANCELLED, evidence)

    @_locked
    def reject(self, cid: str, evidence: str | None = None) -> Order:
        return self._set(cid, REJECTED, evidence)

    @_locked
    def mark_unknown(self, cid: str) -> Order:
        return self._set(cid, UNKNOWN)
