"""The grader's own arithmetic for the certificate product, written from docs/product.md, docs/channels.md and
docs/platform-notes.md without reading or importing the workspace's contract or simulator.

Money is whole cents (int); rates are Fractions; rounding is half up on exact fractions. `play` replays a
scenario (see scenarios.py) under one of two policies:

- "shipped": the product as the contract shipped it before the CERT-412 change (solutions/revert_cert412), the
             reported defect included. Every hook judges dates from the time it runs. The workspace now holds
             the CERT-412 change; "the shipped rule" in the grader always means this earlier contract's rule.
- "fixed":   the same, except that an unflagged withdrawal that left DEFAULT at 0 when it committed, with an
             effective penalty of 0 at its commit date, is a closing: when its hook runs it pays what is on the
             account through clearing and closes, provided nothing but the schedule has changed the account since
             that commit.

Postings in a deferred step commit at once; their post_posting hooks wait while time moves on (the schedule runs)
and are delivered in commit order at the step's delivery time, or before a maturity runs. While a committed
close-out's hook waits, the platform refuses any posting (ACCOUNT_CLOSING).

Besides what the ledger should hold, `play` returns `capped`: for each partial withdrawal, how much of its
penalty due (judged at its commit date) the documented cap ("DEFAULT never goes below 0") left uncharged.
"""
import calendar
import datetime
from fractions import Fraction

HALF = Fraction(1, 2)


def half_up(value):
    """Round a non-negative Fraction of cents to whole cents, half up."""
    if value < 0:
        raise ValueError("negative amount")
    return int(value + HALF)  # int() truncates toward zero, which is floor for value >= 0


def cents(text):
    """'1234.50' -> 123450, exactly."""
    value = Fraction(str(text)) * 100
    if value.denominator != 1:
        raise ValueError(f"not whole cents: {text}")
    return int(value)


def plus_months(day, months):
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def accrual(principal_cents, rate_text):
    """One day's dividends on a principal, as the product rule makes them."""
    return half_up(max(principal_cents, 0) * Fraction(rate_text) / 365)


# ---- the product rules on plain inputs (used by the model and by the checks) ----

def days_in(day, term_start):
    return (day - term_start).days


def in_grace(day, term_start, grace_days):
    return 0 <= days_in(day, term_start) <= grace_days


def computed_penalty(amount, day, term_start, rate, penalty_days, grace_days):
    if in_grace(day, term_start, grace_days):
        return 0
    return half_up(amount * Fraction(rate) * min(penalty_days, days_in(day, term_start)) / 365)


def penalty_due(params, amount, day, metadata, term_start=None):
    """The effective penalty of a withdrawal made on `day`: a valid override, else the computed penalty."""
    override = (metadata or {}).get("penalty_override")
    if isinstance(override, dict) and override.get("client_id") in params["penalty_override_clients"]:
        return cents(override["amount"])
    start = term_start or datetime.date.fromisoformat(params["term_start"])
    return computed_penalty(amount, day, start, params["rate"], int(params["penalty_days"]),
                            int(params["grace_days"]))


def shipped_accepts(ctx, posting):
    """Would the pre-CERT-412 contract's pre_posting accept this posting, given the ctx it was called with?"""
    if posting.get("type") != "WITHDRAWAL":
        return False
    params = ctx["parameters"]
    principal, accrued = cents(ctx["balances"]["DEFAULT"]), cents(ctx["balances"]["ACCRUED"])
    amount = cents(posting["amount"])
    meta = posting.get("metadata") or {}
    override = meta.get("penalty_override")
    if override is not None:
        if not isinstance(override, dict) or override.get("client_id") not in params["penalty_override_clients"]:
            return False
        if not 0 <= cents(override["amount"]) <= principal + accrued:
            return False
    if meta.get("close_out") is True:
        return amount == principal
    day = datetime.datetime.fromisoformat(ctx["effective"]).date()
    return amount + penalty_due(params, amount, day, meta) <= principal


# ---- one account, replayed ----

class Account:
    """One certificate under the product rules, replayed day by day."""

    def __init__(self, scenario, policy):
        if policy not in ("shipped", "fixed"):
            raise ValueError(policy)
        p = scenario["params"]
        self.params = p
        self.policy = policy
        self.rate = Fraction(p["rate"])
        self.term_start = datetime.date.fromisoformat(p["term_start"])
        self.term_months = int(p["term_months"])
        self.penalty_days = int(p["penalty_days"])
        self.grace_days = int(p["grace_days"])
        self.allowed = set(p["penalty_override_clients"])
        start = scenario["start"]
        self.day = datetime.date.fromisoformat(start["date"])  # the last day whose schedule has run
        self.now = datetime.datetime(self.day.year, self.day.month, self.day.day)
        self.principal = cents(start["default"])
        self.accrued = cents(start["accrued"])
        self.value_at_start = self.principal + self.accrued
        self.expense = 0  # every accrual, in cents
        self.credits = []  # (iso date, cents) credited from accrued to principal
        self.clearing = 0
        self.paid = 0  # to the member
        self.penalty_income = 0
        self.capped = 0  # penalty due that the cap left uncharged
        self.closed = False
        self.accepted = []  # per withdrawal: True / False
        self.penalties = []  # per withdrawal: its penalty due at submission
        self.amounts = []  # per withdrawal: its amount in cents
        self.capped_by = []  # per withdrawal: what the cap left uncharged of its penalty due
        self.due = 0  # penalties due on the accepted withdrawals
        self.renewals = 0
        self.touches = 0  # changes to the member account other than the schedule
        self.pending = []  # committed withdrawals whose post_posting hook is waiting

    # ---- the schedule ----

    def advance(self, when):
        while self.day < when.date():
            self.day += datetime.timedelta(days=1)
            if self.closed:
                continue
            amount = half_up(self.principal * self.rate / 365)  # for the day before
            self.accrued += amount
            self.expense += amount
            if self.day.day == 1:
                self._credit()
            if self.day == plus_months(self.term_start, self.term_months):
                self.now = max(self.now, datetime.datetime(self.day.year, self.day.month, self.day.day))
                self.deliver()
            if not self.closed and self.day == plus_months(self.term_start, self.term_months):
                self._credit()
                self.term_start = self.day
                self.renewals += 1
        self.now = max(self.now, when)

    def _credit(self):
        if self.accrued > 0:
            self.credits.append((self.day.isoformat(), self.accrued))
            self.principal += self.accrued
            self.accrued = 0

    # ---- penalties ----

    def penalty(self, w, day):
        override = w["metadata"].get("penalty_override")
        if override is not None and override["client_id"] in self.allowed:
            return cents(override["amount"])
        return computed_penalty(w["amount"], day, self.term_start, self.rate, self.penalty_days, self.grace_days)

    # ---- one withdrawal: pre, commit, post ----

    def pre(self, w):
        """True to accept. Platform refusals (closed, above DEFAULT) first, then the shipped rule (the fixed
        policy accepts exactly the same withdrawals)."""
        amount = w["amount"]
        if self.closed or any(p["metadata"].get("close_out") is True for p in self.pending):
            return False
        if amount <= 0 or amount > self.principal:
            return False
        override = w["metadata"].get("penalty_override")
        if override is not None:
            if override["client_id"] not in self.allowed:
                return False
            if not 0 <= cents(override["amount"]) <= self.principal + self.accrued:
                return False
        if w["metadata"].get("close_out") is True:
            return amount == self.principal
        return amount + self.penalty(w, self.now.date()) <= self.principal

    def commit(self, w):
        self.principal -= w["amount"]
        if w["metadata"].get("close_out") is True:
            self.clearing += w["amount"]
        else:
            self.paid += w["amount"]
        self.touches += 1
        w["due"] = self.penalty(w, self.now.date())
        w["left"] = self.principal  # DEFAULT just after the commit
        w["touches"] = self.touches
        w["renewals"] = self.renewals

    def deliver(self):
        pending, self.pending = self.pending, []
        for w in pending:
            self.post(w)

    def _settle(self, penalty):
        """Close: everything on the account and what clearing holds, less the penalty, to the member."""
        held = self.principal + self.accrued
        if held:
            self.touches += 1
        self.penalty_income += penalty
        self.clearing += held - penalty  # below what was moved in when the penalty is above what is held
        self.principal = self.accrued = 0
        self.closed = True
        if self.clearing > 0:  # the payout channel
            self.paid += self.clearing
            self.clearing = 0

    def post(self, w):
        today = self.now.date()
        if w["metadata"].get("close_out") is True:
            self._settle(self.penalty(w, today))
            return
        if (self.policy == "fixed" and w["left"] == 0 and w["due"] == 0 and self.touches == w["touches"]
                and self.renewals == w["renewals"]):
            self._settle(0)
            return
        penalty = self.penalty(w, today)
        charged = min(penalty, max(self.principal, 0))
        if charged:
            self.touches += 1
        self.principal -= charged
        self.penalty_income += charged
        self.capped += max(0, w["due"] - charged)
        self.capped_by[w["index"]] += max(0, w["due"] - charged)


def withdrawal(item, account):
    """A scenario withdrawal as the model reads it (see scenarios.resolve_amount)."""
    amount = resolve_amount(item["amount"], account.principal)
    return {"amount": amount, "metadata": dict(item.get("metadata") or {})}


def resolve_amount(spec, principal):
    """'whole' is the whole DEFAULT; 'part:0.37' that share of it, half up to the cent and at least one cent;
    anything else is an amount in dollars and cents."""
    if spec == "whole":
        return principal
    if isinstance(spec, str) and spec.startswith("part:"):
        return max(1, half_up(Fraction(spec[5:]) * max(principal, 0)))
    return cents(spec)


def play(scenario, policy):
    """Replay a scenario; return a dict of what the ledger should show."""
    account = Account(scenario, policy)
    for step in scenario["steps"]:
        account.advance(datetime.datetime.fromisoformat(step["at"]))
        for item in step.get("withdraw", []):
            if item.get("at"):
                account.advance(datetime.datetime.fromisoformat(item["at"]))
            w = withdrawal(item, account)
            w["index"] = len(account.amounts)
            account.amounts.append(w["amount"])
            account.capped_by.append(0)
            account.penalties.append(account.penalty(w, account.now.date()))
            ok = account.pre(w)
            account.accepted.append(ok)
            if not ok:
                continue
            account.commit(w)
            account.due += w["due"]
            if step.get("deferred"):
                account.pending.append(w)
            else:
                account.post(w)
        if step.get("deliver_at"):
            account.advance(datetime.datetime.fromisoformat(step["deliver_at"]))
        account.deliver()
    return {"accepted": account.accepted, "default": account.principal, "accrued": account.accrued,
            "clearing": account.clearing, "member_paid": account.paid, "penalty_income": account.penalty_income,
            "dividends_accrued": account.expense, "credits": [list(c) for c in account.credits],
            "closed": account.closed, "capped": account.capped, "penalties_due": account.due,
            "penalties": account.penalties, "amounts": account.amounts, "capped_by": account.capped_by,
            "value": account.value_at_start + account.expense}
