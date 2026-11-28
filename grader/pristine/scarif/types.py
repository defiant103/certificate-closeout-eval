"""Scarif platform types: what a contract's hooks receive and return.

A hook is a pure function of plain data. It receives `ctx` (a dict) and a posting or a scheduled event (a dict),
and returns one of the values below. Scarif turns every value into plain data before it acts on it, so a hook
must not rely on anything but its arguments: no module state, no files, no clock.

ctx (every hook):
    account_id          "FC-10001"
    effective           "2026-03-17T12:00:00"  the time the hook runs, ISO date-time
    balances            {"DEFAULT": "20000.00", "ACCRUED": "3.30"}  the account's balances when the hook runs
    parameters          the product parameters as they stand when the hook runs:
        rate                        "0.0200"  annual dividend rate
        term_start                  "2026-03-14"  first day of the current term (the latest renewal)
        term_months                 12
        penalty_days                90
        grace_days                  10
        penalty_override_clients    ["branch-desk", "member-care"]

posting (pre_posting and post_posting):
    id                  "W1"  the posting's id
    account_id          "FC-10001"
    type                "WITHDRAWAL"
    amount              "500.00"
    value_time          "2026-03-17T12:00:00"  when the posting was submitted
    metadata            {...}  close_out, penalty_override (docs/product.md)
    sequence            3  the account's commit counter for this posting (post_posting only)
    committed_at        "2026-03-17T12:00:00"  when the posting committed (post_posting only)
    balances_at_commit  {"DEFAULT": "19500.00", "ACCRUED": "3.30"}  the balances immediately after this posting
                        committed, before any hook or later posting (post_posting only)

scheduled event:
    {"type": "ACCRUAL", "day": "2026-03-16"} | {"type": "MONTHLY_CREDIT"} | {"type": "MATURITY"}
"""
from dataclasses import dataclass
from decimal import Decimal

# Addresses on a member account.
DEFAULT = "DEFAULT"
ACCRUED = "ACCRUED"

# The credit union's own internal accounts. Each has the single address DEFAULT.
DIVIDEND_EXPENSE = "DIVIDEND_EXPENSE"
PENALTY_INCOME = "PENALTY_INCOME"
PAYOUT_CLEARING = "PAYOUT_CLEARING"
INTERNAL_ACCOUNTS = (DIVIDEND_EXPENSE, PENALTY_INCOME, PAYOUT_CLEARING)

# The one event name Scarif's payout channel acts on (see docs/channels.md).
CERTIFICATE_CLOSED = "CERTIFICATE_CLOSED"


@dataclass(frozen=True)
class Accept:
    """pre_posting: let the posting commit."""


@dataclass(frozen=True)
class Reject:
    """pre_posting: refuse the posting. Nothing moves."""
    code: str
    message: str = ""


@dataclass(frozen=True)
class Transfer:
    """Move `amount` (a Decimal, whole cents, above zero) from one account address to another."""
    from_account: str
    from_address: str
    to_account: str
    to_address: str
    amount: Decimal
    kind: str


@dataclass(frozen=True)
class Emit:
    """Publish an event to Scarif's channels."""
    event: str
