# Ferrix channels and payout clearing

## Where withdrawals go

- **Unflagged withdrawals** (branch, online and phone transfers) are sent straight to the member's own account
  outside Scarif as soon as the posting commits.
- **Close-outs** (metadata `close_out: true`) are sent to `PAYOUT_CLEARING`, the credit union's settlement
  account for closing certificates.

## Settlement through PAYOUT_CLEARING

The payout channel listens for `CERTIFICATE_CLOSED`. When it sees one, it pays the member whatever
`PAYOUT_CLEARING` holds for that account, if that is above zero. A closing that should pay dividends settles this
way: the contract moves them to clearing and emits `CERTIFICATE_CLOSED`, and the channel pays them out.

## Rules the contract must keep

- `PAYOUT_CLEARING` is the credit union's money. After a certificate settles, clearing must be back at zero for
  that account. A contract may never leave it short.
- A member is never paid more than the quote: balance + dividends - penalty.
- After `CERTIFICATE_CLOSED` nothing may be left on the account: `DEFAULT` and `ACCRUED` are both zero.
