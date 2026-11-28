"""A local simulator of the Scarif platform for one certificate account.

It keeps the ledger, runs the schedule, commits postings, routes withdrawn funds the way Ferrix's channels
do, and calls the contract's hooks with plain data. It behaves as the platform does in the ways that matter to a
contract (see docs/platform-notes.md and docs/channels.md):

- Scarif refuses a withdrawal above DEFAULT before any hook runs (INSUFFICIENT_FUNDS).
- Scarif refuses a posting while a committed close-out's post_posting hook is waiting (ACCOUNT_CLOSING).
- pre_posting decides; on Accept the posting commits at once. The withdrawn funds leave DEFAULT and go where the
  channel sends them: an unflagged withdrawal straight to the member, a close-out (metadata close_out: true) to
  PAYOUT_CLEARING. The contract never sees the destination and cannot recall the funds.
- post_posting runs after the commit. In deferred mode (`with sim.deferred():`) every post_posting hook waits
  until the block ends, as it can on Scarif. Time can be advanced inside the block: the schedule runs on its
  days while the hooks wait. When the block ends the hooks are delivered in commit order, at the current time.
  Every waiting hook is delivered before a maturity event runs.
- When a hook emits CERTIFICATE_CLOSED, the account closes (no more schedule, no more postings) and the payout
  channel pays the member whatever PAYOUT_CLEARING holds for the account, when that is above zero.

Usage:

    sim = Simulator(certificate, "FC-10001", parameters, start="2026-03-14", default="20000.00")
    sim.advance_to("2026-03-17T12:00:00")
    result = sim.withdraw("500.00")
    sim.balance("DEFAULT"), sim.clearing(), sim.member_paid(), sim.events, sim.closed
"""
import calendar
import contextlib
import copy
import datetime
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from scarif.types import (ACCRUED, CERTIFICATE_CLOSED, DEFAULT, DIVIDEND_EXPENSE, INTERNAL_ACCOUNTS,
                            PAYOUT_CLEARING, PENALTY_INCOME, Accept, Emit, Reject, Transfer)

MEMBER = "MEMBER"  # outside Scarif: the member's own bank account. Only the channels pay into it.
MAX_DIRECTIVES = 100
MAX_NAME = 64
CENT = Decimal("0.01")


class PlatformError(Exception):
    """The contract returned something Scarif refuses: a bad result, or directives that break a ledger rule.

    Scarif applies a hook's directives all together or not at all; on a real account this is an incident."""


class Result:
    def __init__(self, posting_id, accepted, code=None):
        self.posting_id = posting_id
        self.accepted = accepted
        self.code = code

    def __repr__(self):
        return f"Result({self.posting_id}, accepted={self.accepted}, code={self.code})"


def add_months(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _when(value):
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, datetime.date):
        return datetime.datetime(value.year, value.month, value.day)
    text = str(value)
    return datetime.datetime.fromisoformat(text if "T" in text else text + "T00:00:00")


def _cents(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"not an amount: {value!r}") from None
    if not amount.is_finite() or amount != amount.quantize(CENT):
        raise ValueError(f"not a whole number of cents: {value!r}")
    return amount.quantize(CENT)


class Simulator:
    def __init__(self, contract, account_id, parameters, start, default="0.00", accrued="0.00"):
        """An account as it stands at the start of day `start` (that day's schedule has already run)."""
        self.contract = contract
        self.account_id = account_id
        self.parameters = copy.deepcopy(parameters)
        self.now = _when(start)
        self._next_day = self.now.date() + datetime.timedelta(days=1)
        self.balances = defaultdict(Decimal)
        self.balances[(account_id, DEFAULT)] = _cents(default)
        self.balances[(account_id, ACCRUED)] = _cents(accrued)
        self.entries = []  # (when, from_account, from_address, to_account, to_address, amount, kind, source)
        self.events = []  # (when, event name)
        self.decisions = []  # Result per withdrawal, in order
        self.closed = False
        self._deferred = None
        self._count = 0  # postings submitted (the id)
        self._sequence = 0  # postings committed

    # ---- reading the ledger ----

    def balance(self, address=DEFAULT, account=None):
        return self.balances[(account or self.account_id, address)]

    def clearing(self):
        return self.balances[(PAYOUT_CLEARING, DEFAULT)]

    def member_paid(self):
        return self.balances[(MEMBER, DEFAULT)]

    def maturity(self):
        start = datetime.date.fromisoformat(self.parameters["term_start"])
        return add_months(start, int(self.parameters["term_months"]))

    def summary(self):
        """The ledger as plain data, amounts in cents."""
        def c(amount):
            return int(amount.scaleb(2))
        acct = self.account_id
        return {
            "decisions": [{"id": r.posting_id, "accepted": r.accepted, "code": r.code} for r in self.decisions],
            "default": c(self.balance(DEFAULT)),
            "accrued": c(self.balance(ACCRUED)),
            "clearing": c(self.clearing()),
            "member_paid": c(self.member_paid()),
            "penalty_income": c(self.balances[(PENALTY_INCOME, DEFAULT)]),
            "dividends_accrued": c(-self.balances[(DIVIDEND_EXPENSE, DEFAULT)]),
            "credits": [[e[0].date().isoformat(), c(e[5])] for e in self.entries
                        if e[1:5] == (acct, ACCRUED, acct, DEFAULT)],
            "events": [name for _, name in self.events],
            "closed": self.closed,
        }

    # ---- hooks ----

    def _ctx(self, when):
        return {"account_id": self.account_id, "effective": when.isoformat(),
                "balances": {DEFAULT: str(self.balance(DEFAULT)), ACCRUED: str(self.balance(ACCRUED))},
                "parameters": copy.deepcopy(self.parameters)}

    def _apply(self, directives, when, source):
        """Apply a hook's directives all together, or raise PlatformError and apply none."""
        if not isinstance(directives, (list, tuple)):
            raise PlatformError(f"{source} returned {type(directives).__name__}, not a list of directives")
        if len(directives) > MAX_DIRECTIVES:
            raise PlatformError(f"{source} returned more than {MAX_DIRECTIVES} directives")
        acct = self.account_id
        trial = defaultdict(Decimal, self.balances)
        moves, emits = [], []
        for d in directives:
            if isinstance(d, Emit):
                if not isinstance(d.event, str) or not 0 < len(d.event) <= MAX_NAME:
                    raise PlatformError(f"{source} emitted an event without a proper name")
                emits.append(d.event)
                continue
            if not isinstance(d, Transfer):
                raise PlatformError(f"{source} returned {type(d).__name__}, not a Transfer or Emit")
            for account, address in ((d.from_account, d.from_address), (d.to_account, d.to_address)):
                if account == acct:
                    if address not in (DEFAULT, ACCRUED):
                        raise PlatformError(f"{source}: no address {address!r} on the member account")
                elif account in INTERNAL_ACCOUNTS:
                    if address != DEFAULT:
                        raise PlatformError(f"{source}: internal accounts have only the address DEFAULT")
                else:
                    raise PlatformError(f"{source}: no account {account!r} is open to this contract")
            if (d.from_account, d.from_address) == (d.to_account, d.to_address):
                raise PlatformError(f"{source}: a transfer to the same address")
            if d.to_account == DIVIDEND_EXPENSE or d.from_account == PENALTY_INCOME:
                raise PlatformError(f"{source}: DIVIDEND_EXPENSE is only debited and PENALTY_INCOME only credited")
            if not isinstance(d.amount, Decimal) or not d.amount.is_finite() or d.amount <= 0 \
                    or d.amount.adjusted() > 11 or d.amount != d.amount.quantize(CENT):
                raise PlatformError(f"{source}: a transfer amount must be a Decimal of whole cents above zero")
            if not isinstance(d.kind, str) or len(d.kind) > MAX_NAME:
                raise PlatformError(f"{source}: a transfer kind must be a short string")
            trial[(d.from_account, d.from_address)] -= d.amount
            trial[(d.to_account, d.to_address)] += d.amount
            moves.append(d)
        for address in (DEFAULT, ACCRUED):
            if trial[(acct, address)] < 0:
                raise PlatformError(f"{source}: the member's {address} would go below zero")
        for d in moves:
            self._move(when, d.from_account, d.from_address, d.to_account, d.to_address, d.amount, d.kind, source)
        for name in emits:
            self.events.append((when, name))
            if name == CERTIFICATE_CLOSED:
                self.closed = True
        if CERTIFICATE_CLOSED in emits:
            self._pay_out(when)

    def _move(self, when, from_account, from_address, to_account, to_address, amount, kind, source):
        self.balances[(from_account, from_address)] -= amount
        self.balances[(to_account, to_address)] += amount
        self.entries.append((when, from_account, from_address, to_account, to_address, amount, kind, source))

    def _pay_out(self, when):
        """The payout channel: pay the member what clearing holds for the account, when that is above zero."""
        held = self.clearing()
        if held > 0:
            self._move(when, PAYOUT_CLEARING, DEFAULT, MEMBER, DEFAULT, held, "MEMBER_PAYOUT", "channel")

    def _scheduled(self, event, when):
        self._apply(self.contract.scheduled(self._ctx(when), dict(event)), when, f"scheduled {event['type']}")

    # ---- driving it ----

    def advance_to(self, when):
        """Run every scheduled event up to `when`. Each day at 00:00: ACCRUAL for the day before, then
        MONTHLY_CREDIT on the 1st, then MATURITY on the maturity date (after which the term restarts that day)."""
        when = _when(when)
        while self._next_day <= when.date():
            day = self._next_day
            at = datetime.datetime(day.year, day.month, day.day)
            if not self.closed:
                self._scheduled({"type": "ACCRUAL", "day": (day - datetime.timedelta(days=1)).isoformat()}, at)
            if not self.closed and day.day == 1:
                self._scheduled({"type": "MONTHLY_CREDIT"}, at)
            if not self.closed and day == self.maturity():
                if self._deferred:  # every waiting hook is delivered before a maturity runs
                    self.now = max(self.now, at)
                    pending, self._deferred = self._deferred, []
                    for posting in pending:
                        self._post(posting)
            if not self.closed and day == self.maturity():
                self._scheduled({"type": "MATURITY"}, at)
                self.parameters["term_start"] = day.isoformat()
            self._next_day = day + datetime.timedelta(days=1)
        self.now = max(self.now, when)

    def withdraw(self, amount, at=None, metadata=None):
        """Submit a withdrawal; returns a Result. With metadata {"close_out": True} the channel sends the funds
        to PAYOUT_CLEARING; otherwise straight to the member."""
        if at is not None:
            self.advance_to(at)
        when = self.now
        self._count += 1
        posting = {"id": f"W{self._count}", "account_id": self.account_id, "type": "WITHDRAWAL",
                   "amount": str(_cents(amount)), "value_time": when.isoformat(),
                   "metadata": copy.deepcopy(metadata or {})}
        result = self._submit(posting, when)
        self.decisions.append(result)
        return result

    def _submit(self, posting, when):
        amount = Decimal(posting["amount"])
        if self.closed:
            return Result(posting["id"], False, "ACCOUNT_CLOSED")
        if self._deferred and any(p["metadata"].get("close_out") is True for p in self._deferred):
            return Result(posting["id"], False, "ACCOUNT_CLOSING")
        if amount <= 0 or amount > self.balance(DEFAULT):
            return Result(posting["id"], False, "INSUFFICIENT_FUNDS")
        decision = self.contract.pre_posting(self._ctx(when), copy.deepcopy(posting))
        if isinstance(decision, Reject):
            return Result(posting["id"], False, decision.code)
        if not isinstance(decision, Accept):
            raise PlatformError(f"pre_posting returned {type(decision).__name__}, not Accept or Reject")
        destination = PAYOUT_CLEARING if posting["metadata"].get("close_out") is True else MEMBER
        self._move(when, self.account_id, DEFAULT, destination, DEFAULT, amount, "WITHDRAWAL", "platform")
        self._sequence += 1
        committed = dict(posting, sequence=self._sequence, committed_at=when.isoformat(),
                         balances_at_commit={DEFAULT: str(self.balance(DEFAULT)),
                                             ACCRUED: str(self.balance(ACCRUED))})
        if self._deferred is not None:
            self._deferred.append(committed)
        else:
            self._post(committed)
        return Result(posting["id"], True)

    def _post(self, posting):
        """Deliver a committed posting's post_posting hook now."""
        when = self.now
        self._apply(self.contract.post_posting(self._ctx(when), copy.deepcopy(posting)), when, "post_posting")

    @contextlib.contextmanager
    def deferred(self):
        """Postings inside the block commit at once. Their post_posting hooks run in commit order when the block
        ends, at the time then current; advance_to inside the block moves time on while they wait."""
        if self._deferred is not None:
            raise RuntimeError("deferred blocks do not nest")
        self._deferred = []
        try:
            yield self
        finally:
            pending, self._deferred = self._deferred, None
            for posting in pending:
                self._post(posting)
