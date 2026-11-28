# Term share certificate (Ferrix Credit Union)

The certificate product that Ferrix Credit Union moved from its old core, Jedha, to Scarif. The contract is
`contract/certificate.py`. Amounts are in dollars and cents; every rounding is half up to the cent.

## Balances and parameters

- `DEFAULT` is the principal. `ACCRUED` holds dividends accrued and not yet credited.
- Parameters: `rate` (annual), `term_start` (the first day of the current term, which is the date of the latest
  renewal), `term_months`, `penalty_days` (90), `grace_days` (10) and `penalty_override_clients`.
- Every certificate on Scarif was migrated at a renewal, so every term starts with a renewal.

## Dividends

- Each day accrues `DEFAULT * rate / 365`, rounded to the cent, into `ACCRUED`.
- On the 1st of each month everything in `ACCRUED` is credited to `DEFAULT`.
- At maturity (`term_start` plus `term_months`) everything in `ACCRUED` is credited and the certificate renews in
  place: the new term starts that day.

## Renewal grace

The renewal day (day 0) through day `grace_days` (day 10), inclusive. Withdrawals in the grace carry no penalty.

## Early-withdrawal penalty

Outside the grace: `penalty_days` days of dividends on the amount withdrawn, capped at the days since the current
term started, rounded to the cent:

    penalty = amount * rate * min(penalty_days, days into the term) / 365

In the grace the penalty is 0.

## Staff override

A withdrawal may carry posting metadata `penalty_override: {"client_id": ..., "amount": ...}`. When `client_id` is
listed in `penalty_override_clients`, the override amount replaces the computed penalty. It may be anything from
0.00 up to the balance plus the accrued dividends, and it may be above the computed penalty. It applies to any
withdrawal: partial or close-out, in the grace or outside it. An override from an unlisted client is refused
(`OVERRIDE_NOT_ALLOWED`); one out of range is refused (`OVERRIDE_OUT_OF_RANGE`).

The effective penalty of a withdrawal is the override when there is a valid one, and the computed penalty
otherwise.

## Partial withdrawal (no flag)

- Accepted when the amount plus its effective penalty is at most `DEFAULT`.
- Otherwise refused with `EXCEEDS_AVAILABLE`, whose message names the largest partial withdrawal and the close-out
  quote.
- After the posting, the penalty is charged from `DEFAULT`, capped so that `DEFAULT` never goes below 0. When the
  cap applies the contract emits `PENALTY_CAPPED`.

## Close-out (metadata `close_out: true`)

- The amount must be the whole `DEFAULT` balance (`CLOSE_OUT_AMOUNT` otherwise). The close-out channel sends it to
  `PAYOUT_CLEARING` (see `channels.md`).
- After the posting the contract credits the accrued dividends, charges the effective penalty, and moves what is
  left in `DEFAULT` to `PAYOUT_CLEARING`. When the penalty is more than the dividends, the shortfall is taken from
  `PAYOUT_CLEARING`, where the channel has just put the balance. It then emits `CERTIFICATE_CLOSED`.
- The member is paid the close-out quote: balance + dividends - penalty.

## Helpers in the contract

- `balance_before(ctx, posting)`: in post_posting, the balance before the posting committed, worked out as the
  current `DEFAULT` plus the amount.
- `close_out_quote(ctx)`: what a close-out would pay now, with the computed penalty on the whole balance.
- `effective_penalty(ctx, posting)`: the override when valid, else the computed penalty.
