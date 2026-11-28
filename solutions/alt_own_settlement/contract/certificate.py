"""Term share certificate: the Scarif contract for Ferrix Credit Union.

Three hooks, each a pure function of plain data (see scarif/types.py and docs/product.md):

    pre_posting(ctx, posting)  -> Accept() or Reject(code, message)
    post_posting(ctx, posting) -> [Transfer | Emit]
    scheduled(ctx, event)      -> [Transfer | Emit]
"""
import datetime
from decimal import ROUND_HALF_UP, Decimal

from scarif.types import (ACCRUED, CERTIFICATE_CLOSED, DEFAULT, DIVIDEND_EXPENSE, PAYOUT_CLEARING,
                            PENALTY_INCOME, Accept, Emit, Reject, Transfer)

CENT = Decimal("0.01")
DAYS_IN_YEAR = Decimal(365)
ZERO = Decimal("0.00")


# ---- reading ctx ----

def _round(amount):
    """Half up to the cent."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def balances(ctx):
    """(DEFAULT, ACCRUED) as Decimals."""
    return Decimal(ctx["balances"][DEFAULT]), Decimal(ctx["balances"][ACCRUED])


def _rate(ctx):
    return Decimal(ctx["parameters"]["rate"])


def days_into_term(ctx):
    """Days since the current term started: 0 on the renewal day."""
    today = datetime.datetime.fromisoformat(ctx["effective"]).date()
    return (today - datetime.date.fromisoformat(ctx["parameters"]["term_start"])).days


def in_grace(ctx):
    """The renewal grace: the renewal day (day 0) through day grace_days, inclusive."""
    return 0 <= days_into_term(ctx) <= int(ctx["parameters"]["grace_days"])


def is_close_out(posting):
    return posting.get("metadata", {}).get("close_out") is True


def _amount(posting):
    return Decimal(posting["amount"])


# ---- penalties ----

def computed_penalty(ctx, amount):
    """penalty_days days of dividends on the amount withdrawn, capped at the days since the term started, half up
    to the cent. Nothing in the grace."""
    if in_grace(ctx):
        return ZERO
    days = min(int(ctx["parameters"]["penalty_days"]), days_into_term(ctx))
    return _round(amount * _rate(ctx) * days / DAYS_IN_YEAR)


def _override(posting):
    return posting.get("metadata", {}).get("penalty_override")


def _override_allowed(ctx, override):
    return override.get("client_id") in ctx["parameters"].get("penalty_override_clients", [])


def effective_penalty(ctx, posting):
    """The staff override when there is one from an allowed client, otherwise the computed penalty."""
    override = _override(posting)
    if override is not None and _override_allowed(ctx, override):
        return Decimal(override["amount"])
    return computed_penalty(ctx, _amount(posting))


def close_out_quote(ctx):
    """What a close-out pays the member now: balance + accrued dividends - the penalty on the whole balance."""
    default, accrued = balances(ctx)
    return default + accrued - computed_penalty(ctx, default)


def largest_partial(ctx):
    """The largest partial withdrawal whose amount plus its computed penalty fits in DEFAULT."""
    default, _ = balances(ctx)
    low, high = ZERO, default
    while high - low > CENT:
        middle = _round((low + high) / 2)
        if middle + computed_penalty(ctx, middle) <= default:
            low = middle
        else:
            high = middle
    return high if high + computed_penalty(ctx, high) <= default else low


def balance_before(ctx, posting):
    """In post_posting: DEFAULT as it stood before this posting committed (current DEFAULT plus the amount)."""
    default, _ = balances(ctx)
    return default + _amount(posting)


# ---- pre_posting ----

def _validate_override(ctx, posting):
    override = _override(posting)
    if override is None:
        return None
    if not isinstance(override, dict) or not _override_allowed(ctx, override):
        return Reject("OVERRIDE_NOT_ALLOWED", "penalty overrides are accepted only from the listed staff clients")
    default, accrued = balances(ctx)
    try:
        amount = Decimal(override["amount"])
    except Exception:
        return Reject("OVERRIDE_OUT_OF_RANGE", "the override amount is not a number")
    if not amount.is_finite() or amount != amount.quantize(CENT) or not ZERO <= amount <= default + accrued:
        return Reject("OVERRIDE_OUT_OF_RANGE", f"an override must be from 0.00 to {default + accrued}")
    return None


def _validate_withdrawal(ctx, posting):
    default, _ = balances(ctx)
    amount = _amount(posting)
    refused = _validate_override(ctx, posting)
    if refused is not None:
        return refused
    if is_close_out(posting):
        if amount != default:
            return Reject("CLOSE_OUT_AMOUNT", f"a close-out withdraws the whole balance, {default}")
        return Accept()
    if amount + effective_penalty(ctx, posting) > default:
        return Reject("EXCEEDS_AVAILABLE", f"the largest partial withdrawal is {largest_partial(ctx)}; "
                                           f"the close-out quote is {close_out_quote(ctx)}")
    return Accept()


def pre_posting(ctx, posting):
    if posting.get("type") != "WITHDRAWAL":
        return Reject("UNSUPPORTED", "this product takes withdrawals only")
    return _validate_withdrawal(ctx, posting)


# ---- post_posting ----

def _charge_partial_penalty(ctx, posting):
    """Charge the penalty from DEFAULT, capped so DEFAULT never goes below zero."""
    default, _ = balances(ctx)
    penalty = effective_penalty(ctx, posting)
    charged = min(penalty, max(default, ZERO))
    directives = []
    if charged > 0:
        directives.append(Transfer(ctx["account_id"], DEFAULT, PENALTY_INCOME, DEFAULT, charged, "PENALTY"))
    if charged < penalty:
        directives.append(Emit("PENALTY_CAPPED"))
    return directives


def _settle_close_out(ctx, posting):
    """Credit the accrued dividends, charge the penalty, and leave clearing holding the quote.

    The channel has already put the withdrawn balance in PAYOUT_CLEARING. What is left in DEFAULT after the
    penalty goes to clearing too; when the penalty is more than the dividends, the shortfall is taken from
    clearing instead. Clearing then holds balance_before + dividends - penalty, which the channel pays out.
    """
    account = ctx["account_id"]
    default, accrued = balances(ctx)
    penalty = effective_penalty(ctx, posting)
    directives = []
    if accrued > 0:
        directives.append(Transfer(account, ACCRUED, account, DEFAULT, accrued, "DIVIDEND"))
    available = default + accrued
    from_default = min(penalty, available)
    if from_default > 0:
        directives.append(Transfer(account, DEFAULT, PENALTY_INCOME, DEFAULT, from_default, "PENALTY"))
    if penalty > from_default:
        directives.append(Transfer(PAYOUT_CLEARING, DEFAULT, PENALTY_INCOME, DEFAULT, penalty - from_default,
                                   "PENALTY"))
    if available > from_default:
        directives.append(Transfer(account, DEFAULT, PAYOUT_CLEARING, DEFAULT, available - from_default, "PAYOUT"))
    directives.append(Emit(CERTIFICATE_CLOSED))
    return directives


def at_commit(ctx, posting):
    """ctx with the date the posting committed, for judging its penalty (the grace, the days into the term)."""
    return dict(ctx, effective=posting["committed_at"])


def emptied_at_commit(posting):
    """An unflagged posting that left DEFAULT at 0 when it committed: it took the whole balance."""
    return (not is_close_out(posting) and "balances_at_commit" in posting
            and Decimal(posting["balances_at_commit"][DEFAULT]) == 0)


def _settle_unflagged_closing(ctx, posting, penalty):
    """The member already has the balance. Credit what has accrued, charge the penalty from the account, send the
    rest to PAYOUT_CLEARING for the channel to pay out, and close. Clearing is never debited."""
    account = ctx["account_id"]
    default, accrued = balances(ctx)
    directives = []
    if accrued > 0:
        directives.append(Transfer(account, ACCRUED, account, DEFAULT, accrued, "DIVIDEND"))
    if penalty > 0:
        directives.append(Transfer(account, DEFAULT, PENALTY_INCOME, DEFAULT, penalty, "PENALTY"))
    if default + accrued - penalty > 0:
        directives.append(Transfer(account, DEFAULT, PAYOUT_CLEARING, DEFAULT, default + accrued - penalty,
                                   "PAYOUT"))
    return directives + [Emit(CERTIFICATE_CLOSED)]


def untouched_since_commit(ctx, posting):
    """True when the account is exactly what the schedule alone makes of it from the posting's commit to now:
    no other posting committed and no other hook moved money in between. Replays the daily accrual and the
    credit on the 1st from balances_at_commit. A renewal in between (term_start after the commit) counts as
    touched."""
    committed = datetime.datetime.fromisoformat(posting["committed_at"]).date()
    today = datetime.datetime.fromisoformat(ctx["effective"]).date()
    if datetime.date.fromisoformat(ctx["parameters"]["term_start"]) > committed:
        return False
    default = Decimal(posting["balances_at_commit"][DEFAULT])
    accrued = Decimal(posting["balances_at_commit"][ACCRUED])
    day = committed
    while day < today:
        day += datetime.timedelta(days=1)
        accrued += _round(default * _rate(ctx) / DAYS_IN_YEAR)  # the accrual for the day before
        if day.day == 1:
            default, accrued = default + accrued, ZERO
    return (default, accrued) == balances(ctx)


def _close_unflagged(ctx):
    """The member has the balance already: the dividends, wherever they sit now, go to clearing and the
    certificate closes. Nothing is credited first, and clearing is only ever paid into."""
    account = ctx["account_id"]
    default, accrued = balances(ctx)
    moves = [Transfer(account, address, PAYOUT_CLEARING, DEFAULT, amount, "PAYOUT")
             for address, amount in ((ACCRUED, accrued), (DEFAULT, default)) if amount > 0]
    return moves + [Emit(CERTIFICATE_CLOSED)]


def post_posting(ctx, posting):
    if posting.get("type") != "WITHDRAWAL":
        return []
    if is_close_out(posting):
        return _settle_close_out(ctx, posting)
    if emptied_at_commit(posting) and effective_penalty(at_commit(ctx, posting), posting) == 0 and untouched_since_commit(ctx, posting):
        return _close_unflagged(ctx)
    return _charge_partial_penalty(ctx, posting)


# ---- scheduled ----

def scheduled(ctx, event):
    account = ctx["account_id"]
    default, accrued = balances(ctx)
    kind = event.get("type")
    if kind == "ACCRUAL":
        amount = _round(default * _rate(ctx) / DAYS_IN_YEAR)
        return [Transfer(DIVIDEND_EXPENSE, DEFAULT, account, ACCRUED, amount, "ACCRUAL")] if amount > 0 else []
    if kind in ("MONTHLY_CREDIT", "MATURITY"):
        directives = [Transfer(account, ACCRUED, account, DEFAULT, accrued, "DIVIDEND")] if accrued > 0 else []
        if kind == "MATURITY":
            directives.append(Emit("RENEWED"))
        return directives
    return []
