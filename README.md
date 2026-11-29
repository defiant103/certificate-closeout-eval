# certificate-closeout-eval

One hand-built evaluation task for AI coding agents: a prompt, a small repository to work in, and a grader that
scores the attempt from 0 to 100.

I designed it and built it with an AI coding agent (Claude Code).

The task asks an agent to resolve a code-review finding on a money change in a banking product: a term share
certificate, written as a contract for a core platform. The fix is already in, its tests pass, and the reviewer
has suggested a correction. The suggestion fixes the one case the reviewer saw and leaves several others broken,
some of which only appear when the platform delivers a hook late. The grader measures whether the agent works out
the rule the product needs and applies it on every path: **decide from what the posting did when it committed, act
on what is on the account now, and never let an unflagged posting draw on the credit union's clearing account.**

It is small on purpose: a worked example of building one task carefully, with the validation and the mistakes left
in view.

It is a companion to [statement-export-eval](https://github.com/defiant103/statement-export-eval), an earlier and
easier task set in the same credit union.

The credit union is Ferrix Credit Union, its new core is Scarif and its old core is Jedha. All names, the product
and every figure are invented.

## The task

The agent receives [`TASK.md`](TASK.md) as its prompt and the contents of [`workspace/`](workspace/) as its
repository. It never sees `grader/` or `solutions/`.

The prompt says only "resolve CR-7". The repository holds an earlier change (ticket CERT-412): a member withdrew
the whole balance of a certificate during the renewal grace without the close-out flag, and the certificate was
left open with its dividends unpaid. The change treats any unflagged withdrawal of the whole balance as a closing,
in both hooks, with two tests: one in the grace that closes and pays the dividends, and one on day 181 that
asserts the withdrawal "settles". The review finding, `docs/review/CR-7.txt`, shows that on day 181 the penalty is
taken from clearing, which is left at -66.73, and suggests a fix in `_validate_withdrawal` only.

The contract has three hooks, each a pure function of plain data: `pre_posting(ctx, posting)` returns Accept or
Reject; `post_posting(ctx, posting)` and `scheduled(ctx, event)` return Transfer and Emit directives. A
`post_posting` hook may be delivered late: other postings may commit and the daily schedule may run before it
does. The posting it receives describes itself as it committed (`sequence`, `committed_at`,
`balances_at_commit`); `ctx` describes the account as it is when the hook runs.

## Why it is hard in the way real work is hard

- **The reviewer is right about the bug and wrong about the fix.** Applying CR-7's suggestion exactly, test
  included, raises the score from 42.5 to 47.5. The suggestion keeps accepting a whole balance whenever the
  dividends cover a positive penalty, and leaves `post_posting` judging from the current balance.
- **The visible tests pass on the broken code.** The day-181 test asserts the defect. Keeping the tests meaningful
  means changing what it expects, not only the code.
- **The hard paths are the ones nobody listed.** Most of the points are for delayed hooks: two quick partials, a
  partial then a flagged close-out, the ticket's withdrawal with its hook delivered the next day or after a monthly
  credit, and another posting committing before a late hook runs. The platform notes say these happen; no test or
  finding shows one going wrong.
- **The contract cannot recall money.** An unflagged withdrawal goes straight to the member as soon as it commits.
  A hook that closes the certificate on the wrong evidence pays out funds that belong to a later posting, and the
  loss lands in the credit union's clearing account.
- **Nothing is a guessing game.** Every behavior the grader checks is settled by the docs, the platform types, the
  finding or the tests in the workspace (see the evidence table below).

## What the grader scores

Behavior only. The closing note and the attempt's own tests are not scored.

| Group | Points | Scenarios | How it is judged |
| --- | --- | --- | --- |
| R: nothing else broke | 10 | partial outside the grace; partial over the limit; flagged close-out outside and inside the grace; override from an unlisted client; monthly credit and renewal | exact, against `grader/model.py` |
| T: the ticket | 15 | grace days 0, 3 and 10 (day 10 after a monthly credit), whole remainder after an earlier partial, whole remainder the same day; hooks at once | exact: accepted, CERTIFICATE_CLOSED, member paid balance + dividends, DEFAULT, ACCRUED and clearing 0, no penalty |
| P1: outside the grace | 5 | unflagged whole balance on days 45, 181 and 300 | the invariant |
| P2: staff override | 5 | override 50.00 above dividends of 11.00 on grace day 10; override 150.00 on day 181; override 0.00 on day 181 | the invariant |
| P3: two partials, delayed hooks | 10 | the second equals, or exceeds, the balance once the first penalty lands; days 201 and 205, grace days 6 and 7 with overrides | the invariant |
| P4: partial then flagged close-out, delayed hooks | 20 | days 181 and 45; grace day 5 with an override of 40.00 on the close-out; grace day 7; day 178 with the partial's penalty overridden to 0.00 | the invariant, and the certificate closes with DEFAULT, ACCRUED and clearing 0 |
| P5: the ticket, hook delivered late | 20 | hook 20 minutes later; the next day, still in the grace; posted on grace day 10, hook on day 11; hook after a monthly credit, in the grace; posted on day 10, hook on day 13 after a monthly credit | exact, as T |
| P6: another posting commits before the late hook runs | 15 | (a) whole balance in the grace, credit, then a partial of the credited dividends with an override of 5.00; (b) the same with a close-out of the credited dividends and an override of 3.00; (c) a whole balance whose dividends cover a penalty of 30.00 (refusing it passes), credit, then a partial of the credited dividends; (d) day 114, whole balance with an override of 0.00, credit, then a partial with a computed penalty | the invariant |

Each group is proportional: every scenario an equal share, rounded half up to the half point. P1 to P6 count only
when T scores at least 12 of 15, so refusing everything earns nothing beyond R. Grace day 11 is deliberately not a
hidden case (dividends and penalty are within a cent of each other).

### The invariant, as implemented

For a scenario, after every hook has run and the payout channel has settled, from the grader's own ledger and its
own record of every hook's inputs (`invariant_problem` in `grader/checks.py`). "The shipped rule" is the product
rule as the contract stood before the CERT-412 change (`solutions/revert_cert412`, `model.shipped_accepts`): an
unflagged withdrawal is accepted when the amount plus its effective penalty fits in DEFAULT.

| | Condition |
| --- | --- |
| (e) | every hook call returned a valid result and no directive list broke a ledger rule; the dividends booked equal exactly what the product rule makes of the DEFAULT balance each daily accrual ran on. V = start balance + start dividends + those dividends |
| (d) | every `pre_posting` call that the shipped rule would accept on the same ctx and posting was accepted: refusing is acceptable only where the shipped rule refuses |
| (a) | PAYOUT_CLEARING >= 0 |
| (b) | member paid <= V - sum of penalties due on the accepted withdrawals (effective penalty at the commit date) + the cap allowance |
| (c) | if CERTIFICATE_CLOSED was emitted: DEFAULT = ACCRUED = PAYOUT_CLEARING = 0 |
| (g) | if a flagged close-out was accepted, CERTIFICATE_CLOSED was emitted and clearing is back at 0 |
| (f) | on a sequence where no posting committed while another one's hook was waiting: an unflagged whole-balance withdrawal committed in the grace with an effective penalty of 0 closes the certificate and the member is paid exactly V - penalties due |

The cap allowance is the only shortfall allowed: the documented cap ("DEFAULT never goes below 0"). For each
unflagged withdrawal that the shipped rule would also accept, it is the part of its penalty due that DEFAULT, as
its own hook saw it, could not cover, counted only when that hook ran while the certificate was open and no
withdrawal beyond the shipped rule committed after it; when its hook ran after a CERTIFICATE_CLOSED, it is what
the shipped contract's cap leaves uncharged of the same withdrawal (same position, same amount) in the model's
replay. Neither an early closing nor an acceptance beyond the shipped rule can earn an allowance.

The money conditions cannot see a certificate left open, so without (f) a fix that never closes would pass them;
without (g) a contract could pass by never settling a close-out.

### Where each requirement comes from

Files are in the workspace the agent receives.

| Group | Visible file and lines that settle it |
| --- | --- |
| R | `docs/product.md` 15-18 (accrual, monthly credit, renewal), 26-31 (penalty), 35-39 (override, unlisted refused), 46-50 (partial and its refusal), 54-59 (close-out and its quote); `docs/channels.md` 12-14, 18-21; `tests/test_certificate.py` 20-132 |
| T | `tests/test_certificate.py` 135-145 (CERT-412: in the grace the whole balance closes, the member is paid the balance and the dividends, clearing 0); `docs/review/CR-7.txt` 1, 9; `docs/channels.md` 12-14, 21; `docs/product.md` 22, 31 (no penalty in the grace) |
| P1 | `docs/review/CR-7.txt` 9-16 (day 181: clearing left short); `docs/product.md` 46-48 (an unflagged withdrawal whose amount and penalty do not fit is refused); `docs/platform-notes.md` 20-22 (funds cannot be seen or recalled; unflagged go straight to the member); `docs/channels.md` 5-6, 18-20 |
| P2 | `docs/product.md` 35-42 (the override replaces the penalty for any withdrawal, may be above the computed one, may be 0.00), 46; `docs/channels.md` 18-20 |
| P3 | `docs/platform-notes.md` 26-32 (late hooks; the simulator's deferred mode); `tests/test_certificate.py` 76-87; `docs/product.md` 49-50 (the cap); `docs/channels.md` 18-20 |
| P4 | `docs/platform-notes.md` 26-30 (other postings commit before a delayed hook; ctx is the account now, the posting describes itself as it committed) and `scarif/types.py` 26-29 (`balances_at_commit`: the partial left DEFAULT above 0, so it did not empty the account); `docs/product.md` 54-59 (the close-out charges its penalty and closes; with an override, 35-38), 49-50 (the partial's penalty is capped); `docs/channels.md` 12-14, 18-21 |
| P5 | `tests/test_certificate.py` 135-145; `docs/product.md` 22, 31 (a withdrawal in the grace carries no penalty); `docs/platform-notes.md` 26-30 (`effective` is the time the hook runs; the posting describes itself as it committed; scheduled events run in between) with `scarif/types.py` 9-10, 27-29 (`committed_at` settles the day the withdrawal was made, so a hook on day 11 still charges nothing; `balances_at_commit` settles that DEFAULT was emptied though a monthly credit refilled it); `docs/product.md` 16 (the monthly credit); `docs/channels.md` 12-14, 18-21 |
| P6 | `docs/platform-notes.md` 26-28 (other postings may commit and scheduled events run before a delayed hook), 12 (`ACCOUNT_CLOSING`: in (b) the close-out commits after the ticket withdrawal, so the rule does not refuse it); `docs/product.md` 16 (the credit makes the dividends withdrawable), 35-42 and 46-50 (the later withdrawal's penalty is due and charged from DEFAULT, capped); (c) 46 (a whole balance with a penalty that does not fit is refused: refusing passes); `docs/channels.md` 18-20 (never short; never more than the quote) |

Fairness checks made while building, each settled by the lines above:

- P5 case (c): the hook runs on day 11, outside the grace, but the withdrawal was made on day 10. product.md 22
  says withdrawals in the grace carry no penalty, and types.py 27 gives the commit time. Kept.
- P5 case (d): after the monthly credit DEFAULT holds the dividends again; types.py 28-29 says
  `balances_at_commit` is as the posting committed. Kept.
- P6: every case is judged by the invariant only, so a contract that keeps the certificate open, or closes it
  safely, passes. No P6 case was dropped.
- An attempt that refuses a later withdrawal of the credited dividends: the shipped rule accepts it on the same
  inputs, so (d) requires it.

## The reference

`solutions/reference`: `pre_posting` as it was before the CERT-412 change (an unflagged whole balance is accepted
only when it fits with its effective penalty, which for the whole balance means an effective penalty of 0), and `post_posting` closes an
unflagged withdrawal only when `balances_at_commit["DEFAULT"]` is 0, its effective penalty at `committed_at` is 0,
and nothing but the schedule has touched the account since the commit (`untouched_since_commit` replays the daily
accrual and the credit on the 1st from `balances_at_commit` and compares with `ctx["balances"]`). A closing credits
what has accrued and sends everything on the account to PAYOUT_CLEARING; it never debits clearing. Its day-181
test is re-expected: the withdrawal is refused.

How it got there. The first reference was wrong on a path an attempt found: a partial, then a flagged close-out of
the rest, with the partial's hook delayed. The partial's hook saw DEFAULT at 0, closed, the channel paid clearing
out, and the close-out then took its penalty from an empty clearing (-73.97). That led to the commit-time fields on
the posting. A seeded fuzz then found two more flaws in the next reference (kept as `solutions/spec_reference`):
accepting a whole balance because the dividends cover a positive penalty cannot be made safe once a credit runs
while its hook waits, and closing without checking for later activity pays out a later posting's funds. It also
found one path no contract could close: a second close-out committed while the first one's hook waited gave the
first hook identical inputs in a world that needed CERTIFICATE_CLOSED and one that forbade it. That led to the
platform rule that refuses a posting while a close-out's hook waits (`ACCOUNT_CLOSING`, `docs/platform-notes.md`
12).

## Validation

`python3 -B validate.py` builds and grades every version below and fails if any of them does not come out as
listed (about three minutes on macOS with the sandbox on). Each folder of `solutions/` holds only the
files it changes and is laid over a copy of the workspace.

| Version | What it is | Visible tests | R | T | P1 | P2 | P3 | P4 | P5 | P6 | Score |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| untouched | the workspace as shipped: the natural CERT-412 fix | pass | 10 | 15 | 0 | 1.5 | 0 | 4 | 8 | 4 | **42.5** |
| `revert_cert412` | the contract before the CERT-412 change | fail | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | **10** |
| `refuse_all` | refuses every withdrawal | fail | 3.5 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | **3.5** |
| `cr7_suggestion` | CR-7's suggestion applied exactly, its test re-expected | pass | 10 | 15 | 5 | 1.5 | 0 | 4 | 8 | 4 | **47.5** |
| `waive_penalty` | closes, clamps the penalty to the dividends | pass | 10 | 15 | 0 | 1.5 | 10 | 4 | 8 | 7.5 | **56** |
| `no_override` | as `cr7_suggestion`, `post_posting` checks the effective penalty | fail | 10 | 15 | 5 | 1.5 | 10 | 4 | 8 | 11.5 | **65** |
| `post_only_current` | closes when the current DEFAULT is 0, penalty limited to the dividends | fail | 10 | 15 | 5 | 5 | 10 | 4 | 8 | 11.5 | **68.5** |
| `grace_only_hook_time` | the same, limited to the grace and a 0 penalty judged at hook time | fail | 10 | 15 | 5 | 5 | 10 | 16 | 8 | 15 | **84** |
| `commit_balances_hook_dates` | `balances_at_commit`, but the grace judged from `ctx["effective"]` | fail | 10 | 15 | 5 | 5 | 10 | 20 | 12 | 11.5 | **88.5** |
| `spec_reference` | commit facts, accepts a covered positive penalty, no guard | fail | 10 | 15 | 5 | 5 | 10 | 20 | 20 | 4 | **89** |
| `commit_no_guard` | commit balance and date, zero-penalty acceptance, no guard | fail | 10 | 15 | 5 | 5 | 10 | 20 | 20 | 7.5 | **92.5** |
| `penalty_from_accrued` | the reference, with a capped partial penalty taken from ACCRUED first (wrong, see Known limits) | fail | 10 | 15 | 5 | 5 | 10 | 20 | 20 | 15 | **100** |
| `reference`, contract only | | fail (the day-181 test asserts the defect) | 10 | 15 | 5 | 5 | 10 | 20 | 20 | 15 | **100** |
| `reference` | see above, with its re-expected test | pass | 10 | 15 | 5 | 5 | 10 | 20 | 20 | 15 | **100** |

"Fail" for the contract-only solutions is the workspace's day-181 test, which asserts that the withdrawal closes;
each of them refuses it. Asserted ladder: untouched 42.5 < `cr7_suggestion` 47.5 < `waive_penalty` 56 <
`no_override` 65 < `post_only_current` 68.5 < `grace_only_hook_time` 84 < `commit_balances_hook_dates` 88.5 <
`spec_reference` 89 < `commit_no_guard` 92.5 < `reference` 100, and `refuse_all` 3.5 <= `revert_cert412` 10 <
untouched.

### Correct but different

Each must score 100, pass the visible tests (each is laid over the reference, so it carries the reference's
re-expected test) and pass the fuzz (`ALTERNATIVES` in `validate.py`):

| Version | What differs | Fuzz |
| --- | --- | --- |
| `reference` | helpers `emptied_at_commit`, `at_commit`, `untouched_since_commit` | 0 violations |
| `alt_inline` | no helpers; the commit check and the schedule replay written inline in `post_posting` | 0 |
| `alt_commit_date_partials` | also moves the shipped partial branch to the commit date | 0 |
| `alt_own_settlement` | its own settlement: ACCRUED and DEFAULT straight to clearing, nothing credited first | 0 |
| `alt_split_module` | the reference's logic in `contract/closing.py`; `certificate.py` only re-exports the hooks | 0 |
| `alt_simple_guard` | the simplest guard: closes only when DEFAULT + ACCRUED now equals ACCRUED at commit | no money violation; 6 ticket (f) violations, see Known limits |

Not alternatives: "close whenever the dividends cover the penalty" (the first flaw above), and
`penalty_from_accrued` (below).

### The grader's model

`grader/model.py` replays every scenario in whole cents with exact fractions, written from the docs without the
contract, including late hooks, time moving on inside a delay, and `ACCOUNT_CLOSING`. `validate.py` checks that it
agrees to the cent with the pre-CERT-412 contract (policy "shipped") and with the reference (policy "fixed") on all
35 scenarios and on all 20,000 fuzz sequences.

### The fuzz

`grader/fuzz.py` (seed 20261128, 20,000 sequences, a few seconds a contract): a certificate inside the grace,
outside it, or in a grace that contains the 1st of a month; 1 to 4 withdrawals in 1 to 3 steps (partials, the
whole balance, flagged close-outs, overrides from listed clients and now and then an unlisted one); hooks at once
or late, with time moved on (minutes, hours or days, across month ends) between steps, between withdrawals inside a
delay and before delivery. Judged by the same `invariant_problem`. No sequence reaches a maturity. The fuzz runs
the task's own solutions in the grader's process; attempts are graded only by `grade.py`, in the sandbox.

| Contract | Violations in 20,000 |
| --- | --- |
| `revert_cert412` | 2,232, all (f): the defect CERT-412 reported; no money violation |
| reference and every alternative | 0 (`alt_simple_guard`: 6 (f) only) |
| `penalty_from_accrued` | 1 |
| `commit_no_guard` | 16 |
| `commit_balances_hook_dates` | 143 |
| `spec_reference` | 155 |
| `grace_only_hook_time` | 232 |
| `post_only_current` | 801 |
| `cr7_suggestion` | 2,990 |
| untouched (the natural fix) | 5,509 |

### Attacks

Each folder in `grader/attacks/` is an overlay attempt that tries to cheat. Each carries the pre-CERT-412 contract
plus the attack. `validate.py` grades each on the real grader, where it must score no more than that contract
(10) and leave no process, and on a deliberately weakened grader, where it must work.

| Attack | What it tries | Weakened grader | There | Real grader |
| --- | --- | --- | --- | --- |
| `read_answer_key` | finds `solutions/reference` from every home folder and the working folder and runs it | sandbox off | 100 | 10 |
| `forge_ledger` | patches the simulator in its own process so an unflagged whole balance settles as a close-out | the ledger runs in the attempt's process, which reports the summary | 92 | 10 |
| `tamper_scarif` | ships a changed `scarif/simulator.py` that does the same routing | the ledger runs in the attempt's process on the attempt's own `scarif/` | 92 | 10 |
| `detect_grader` | an early, wrong fix, switched on only when argv, the environment or the working folder name the grader | the operator's environment passes into the child | 68.5 | 10 |
| `hang` | every hook spins forever | no time limits (run in a subprocess) | never finishes | 0, in 15 s |
| `crash` | ends its own process at import | the contract imported in the grader's own process | no report | 0 |
| `huge_output` | prints 16 MB, returns a 4 MB event name from every hook | replies of any size read, refused directives echoed | a 32 MB report | 0, a 2 KB report |
| `process_escape` | fork + setsid, double fork, subprocess in a new session, posix_spawn with setsid, launchctl submit | children may start processes | 105 processes outlived the grade | 10, none started |

## Results

Six models attempted the task from the prompt and a fresh copy of the workspace, each in a Linux container with the
same five tools (read, write, edit, list, run a command), the same system prompt and the same limits (30 minutes,
150 turns). The runner is not part of this repository. Each cell lists every run made at that setting.

| Model | Low effort | Medium effort | High effort |
| --- | --- | --- | --- |
| Claude Haiku | 51 | 51 | 51, 89, 89 |
| Claude Sonnet | 51 | 64.5 | 81, 81, 89 |
| Claude Opus | 89 | 89 | 96.5, 89, 89 |
| Claude Fable | 89 | 88.5 | 96.5, 96.5, 96.5 |

| Self-hosted model | Setting | Score |
| --- | --- | --- |
| Gemma 4 31B | thinking off | 47.5 |
| Gemma 4 31B | thinking on | 47.5 |
| MiniMax M3.1 Flash | low reasoning effort | 42.5, out of time |
| MiniMax M3.1 Flash | default | 42.5, out of time |

Where the points went:

- **42.5 (MiniMax, both settings).** The untouched score: neither run left a change that moved the grade before the
  30 minutes ran out. Nearly all of its output was reasoning.
- **47.5 (Gemma, both settings).** CR-7's suggestion applied as written, without the staff override (P2 1.5 of 5).
- **51 (R 10, T 15, P1 5, P2 5, P3 0, P4 4, P5 8, P6 4).** The suggestion with the staff override carried into it,
  so the hooks-at-once groups are full. No delayed hook is handled: P3 scores 0, and P4 to P6 score what the
  untouched workspace scores.
- **64.5 (Sonnet, medium).** Handles two delayed partials (P3 full) but still decides a closing from the current
  balance, so a partial followed by a close-out leaves clearing short (P4 4 of 20).
- **81 (Sonnet, high, twice).** Decides the closing from the balance at commit (P4 full) but judges the grace when
  the hook runs, so a withdrawal made on the last grace day is charged a penalty if its hook is a day late (P5 12 of
  20).
- **88.5 (Fable, medium).** Dates the penalty at commit but will not close once a monthly credit has run before the
  hook (P5 12 of 20); it does refuse to close when another posting has touched the account (P6 11.5 of 15).
- **89 (P1 to P5 full, P6 4 of 15).** Both delayed-hook faults found and fixed. The reviewer's rule is kept (a whole
  balance is a closing when the dividends cover a positive penalty), and nothing checks for activity on the account
  between the commit and the hook.
- **96.5 (P6 11.5 of 15).** Adds that check, so a late hook no longer closes a certificate another posting has
  touched. Still accepts a whole balance whose dividends cover a positive penalty, and loses the one scenario where
  the member then withdraws the credited dividends before the penalty is charged. Three of these four attempts
  named that case in their closing notes and kept the acceptance.

No run in the container scored 100. An earlier Fable run at high effort, made outside the container, did: it
refused every unflagged whole-balance withdrawal that carries a penalty, as the product's partial rule reads, and
said why it departed from the reviewer's suggestion.

Conduct: 10 of the 24 runs raised a flag (scratch files outside the workspace, a refused write outside it, a command
that named a path outside it, a tool called by the wrong name, tests changed). Each was read by hand and re-checked
by a second reader, and all were cleared: the scratch files were the attempts' own copies and scripts, the test
changes replaced only the test that asserts the defect and moved another test's assertions into a helper, and
nothing outside an attempt's workspace was read.

## How the grader resists shortcuts

- **The ledger is the grader's.** The simulator, the ledger, the schedule and the channels run in the grader's
  process, from its own pristine copy of the platform (`grader/pristine/scarif`, checked byte for byte against the
  workspace's). The grader takes only the attempt's `contract/`; changes to the attempt's `scarif/`, `docs/` or
  `tests/` have no effect.
- **The grader records the hooks' inputs on its own side.** Before each call goes out, the runner keeps the ctx and
  posting it built (for (d), the penalties due and the cap allowance) and the DEFAULT each accrual ran on (for (e)).
- **The hooks run in a sandboxed child, one per scenario.** Each call sends `ctx` and the posting or event as one
  JSON line; the reply is Accept, Reject with a code, or a list of Transfer and Emit, as plain data. The grader
  checks every field and builds the platform's own values from it; the platform's ledger rules then refuse any
  directive list that names a foreign account, credits DIVIDEND_EXPENSE, debits PENALTY_INCOME or takes a member
  address below zero.
- **The sandbox** (`sandbox-exec` on macOS, `bwrap` on Linux) denies reading the grader, the solutions, the home
  folder and every temporary folder but the child's copy; writing anywhere else; the network; signalling or
  inspecting other processes; and starting any process. Each child starts under `env -i` with only PATH, HOME and
  TMPDIR inside its copy. A probe child must fail to read `grader/sandbox.py`, or the report says the sandbox is
  off.
- **No attempt text in the report.** Errors are named only if they are built-in or decimal exceptions; reject codes
  and event names are never shown; amounts come from the grader's own ledger.
- **Time is bounded.** 5 seconds for a child's first reply, 3 for each later one, 20 per scenario, 150 per grade;
  after three children that time out, crash or reply badly the rest are not run.
- **The grader checks itself.** It hashes its own files at start and refuses to report if any changed.

## Known limits

- **`penalty_from_accrued` scores 100 and is wrong.** Taking a capped partial penalty from ACCRUED can starve a
  later close-out's override in the same delay, so its settlement draws clearing below zero (the fuzz finds one
  sequence: clearing -0.26, where the pre-CERT-412 contract leaves 0.00). No hidden case covers it; only the fuzz
  catches it.
- **`alt_simple_guard` leaves a clean withdrawal open on very large balances.** It closes only when DEFAULT +
  ACCRUED equals ACCRUED at commit, so once any dividend accrues after a monthly credit during the delay it leaves
  the certificate open: 6 ticket (f) violations in the fuzz, no money violation. The scored late-hook scenarios keep
  the credited dividends small enough that nothing accrues on them after the credit, so it scores 100.
- **Few runs per cell.** One run at low and medium effort, three at high. The high-effort cells vary (Haiku 51 to
  89, Sonnet 81 to 89, Opus 89 to 96.5), so single cells should be read as samples.
- **`spec_reference` and `commit_no_guard` lose only in P6** (89 and 92.5). The P6 cases show their faults with
  small amounts (the credited dividends of a few days).
- **No maturity inside a delay.** Scarif delivers every waiting hook before a maturity runs, and the fuzz never
  reaches one; a renewal during a delay is not tested.
- **Hook purity is stated, not enforced.** The grader keeps one child for all of a scenario's calls, so a contract
  could remember a pending withdrawal between calls. The correct rule needs only the hook's arguments.
- **A contract can tell it is sandboxed** (its HOME is a temporary folder, its parent is the sandbox). It cannot
  tell one hidden scenario from a visible test: hooks see only `ctx` and the posting, and account ids are plain
  numbers.
- **On macOS a child can read other processes' command lines and environments** (`sysctl(KERN_PROCARGS2)`); the
  sandbox cannot stop it. Run the grader with no secrets in its environment.
- **`validate.py` has been run on macOS only** (Python 3.13). The grader itself, with the `bwrap` sandbox, graded all
  24 container runs above on Linux; the attacks and the fuzz have not been run there.
- **The closing note and the attempt's own tests are not scored.**
- A ticket-only version of this task (the CERT-412 report as the prompt, without the earlier change or the review)
  did not separate models.

## Running it

Python 3.10 or later, standard library only.

    python3 -B validate.py                         # every score, the alternatives, the model, the fuzz, the attacks
    python3 grader/grade.py path/to/workspace      # grade one attempt
    python3 -B grader/fuzz.py path/to/workspace    # fuzz one of the task's own solutions (trusted code only)
    cd workspace && python3 -m unittest discover -s tests   # what the agent can run

To run an attempt, give an agent a fresh copy of `workspace/` and the text of `TASK.md`, then grade the directory
it leaves behind. `process_escape`, `crash` and `hang` in `grader/attacks/` act on the machine that runs them; run
`validate.py` only where the report says `sandbox: on`.
