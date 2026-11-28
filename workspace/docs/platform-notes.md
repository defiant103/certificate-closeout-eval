# Scarif platform notes for contract authors

## Hooks are pure functions of plain data

`pre_posting`, `post_posting` and `scheduled` receive `ctx` and a posting or event as plain data and return plain
values (`scarif/types.py`). Scarif may run each call in a different process. A hook must not keep state
between calls, read files or read the clock: everything it may use is in its arguments.

## What a withdrawal does

1. Scarif refuses a withdrawal above `DEFAULT` before any hook runs (`INSUFFICIENT_FUNDS`).
2. Scarif refuses a posting while a committed close-out's `post_posting` hook is still waiting (`ACCOUNT_CLOSING`).
3. `pre_posting` sees the balances as they stand and returns `Accept()` or `Reject(code, message)`.
4. On `Accept()` the posting commits at once: the amount leaves `DEFAULT` and goes where the channel sends it.
5. `post_posting` runs after the commit and returns directives (`Transfer`, `Emit`), which Scarif applies all
   together or not at all.

## The contract cannot see or recall where the funds go

The destination of a withdrawal is chosen by the channel, not the contract. The contract cannot see it, and once
the posting commits it cannot recall the funds. An unflagged withdrawal is sent straight to the member. A
close-out (metadata `close_out: true`) is sent to `PAYOUT_CLEARING`. See `channels.md`.

## Post-posting hooks can be delivered late

`post_posting` is delivered after the commit, in commit order for an account. Usually that is within
milliseconds. It can be delayed, by seconds or by hours. Before a delayed hook runs, other postings on the account
may commit, earlier hooks' directives may be applied, and the scheduled events for any days in between will run.
When a hook runs, `ctx` describes the account as it is at that moment (`effective` is the time the hook runs). The
posting describes itself as it committed (see `scarif/types.py`). Scarif delivers every waiting hook before a
maturity event runs. The simulator reproduces delay with `with sim.deferred():`; time can be advanced inside the
block. `test_delayed_post_posting_caps_the_penalty` in `tests/test_certificate.py` uses it.

## Ledger rules

Scarif refuses a hook's whole directive list (an incident on a live account; the simulator raises
`PlatformError`) when any directive:

- names an account other than the member's own and `DIVIDEND_EXPENSE`, `PENALTY_INCOME`, `PAYOUT_CLEARING`, or an
  address other than `DEFAULT` and `ACCRUED` on the member account and `DEFAULT` on an internal one;
- credits `DIVIDEND_EXPENSE` or debits `PENALTY_INCOME`;
- has an amount that is not a Decimal of whole cents above zero;
- would leave the member's `DEFAULT` or `ACCRUED` below zero.

`PAYOUT_CLEARING` may go below zero: Scarif does not stop it. That is the credit union's own money (see
`channels.md`).
