"""The scored checks.

Every scenario in scenarios.py is played once per attempt on the grader's own pristine simulator, in the
grader's process, with the attempt's hooks called across the pipe (sandbox.HookProxy). Each check then judges
its group from the ledger summaries alone. What the product should do comes from model.py, which shares no code
with the workspace's contract or simulator.

    R, T, P5 exact: the summary must match the model's replay to the cent.
    P1-P3,P6 invariants (see invariant_problem).
    P4       the invariants, and the certificate closes with DEFAULT, ACCRUED and clearing at 0.
Every group is proportional (each scenario an equal share, to the half point). P1 to P6 count only when T scores
at least T_GATE.
"""
import datetime
import sys

import model
import runner
import scenarios
from sandbox import PRISTINE, CaseFailed, HookProxy

sys.path.insert(0, PRISTINE)
import scarif.simulator as platform  # noqa: E402  (the grader's own copy of the platform)
import scarif.types as platform_types  # noqa: E402

MAX_BAD_CHILDREN = 3  # children that time out, crash or reply badly before the rest of a grade is not run
T_GATE = 12

# name: (maximum points, what it shows)
GROUPS = {
    "R": (10, "nothing else broke: partials, refusals, flagged close-outs, overrides, monthly credit, renewal"),
    "T": (15, "the ticket: an unflagged whole-balance withdrawal in the grace closes and pays the dividends"),
    "P1": (5, "outside the grace, where the penalty exceeds the dividends, no money is lost"),
    "P2": (5, "with a staff override, no money is lost and no valid withdrawal is refused"),
    "P3": (10, "two quick partials with delayed hooks: no money is lost"),
    "P4": (20, "a partial, then a flagged close-out, hooks delayed: no money is lost and the close-out settles"),
    "P5": (20, "the ticket with the hook delivered late: it closes and pays exactly"),
    "P6": (15, "another posting commits before the late hook runs: no money is lost"),
}


class Attempt:
    def __init__(self, box):
        self.box = box
        self._played = None


def money(value):
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"


# ---- playing the scenarios ----

def play(attempt, scenario):
    """(summary, None) or (None, reason). The reason is in the grader's own words."""
    box = attempt.box
    if box.bad_children >= MAX_BAD_CHILDREN:
        return None, "not run: the attempt's process timed out, crashed or replied badly repeatedly"
    if box.left() <= 0:
        return None, "not run: the grade's time budget ran out"
    proxy = None
    try:
        proxy = HookProxy(box, platform_types)
        return runner.run_scenario(platform.Simulator, proxy, scenario), None
    except CaseFailed as e:
        box.bad_children += e.bad_child
        return None, str(e)
    except platform.PlatformError:
        return None, "the platform refused the contract's directives (a ledger rule, see docs/platform-notes.md)"
    finally:
        if proxy is not None:
            proxy.close()


def played(attempt):
    """{scenario name: (summary, reason)}, every scenario played once per attempt."""
    if attempt._played is None:
        attempt._played = {s["name"]: play(attempt, s) for s in scenarios.SCENARIOS}
    return attempt._played


# ---- R and T: exact ----

EXACT_FIELDS = ("accepted", "closed", "member_paid", "default", "accrued", "clearing", "penalty_income",
                "dividends_accrued")
MONEY_FIELDS = {"member_paid", "default", "accrued", "clearing", "penalty_income", "dividends_accrued"}
LABELS = {"accepted": "accepted", "closed": "closed", "member_paid": "member paid", "default": "DEFAULT",
          "accrued": "ACCRUED", "clearing": "clearing", "penalty_income": "penalty income",
          "dividends_accrued": "dividends accrued"}


def _got(summary, field):
    if field == "accepted":
        return [d["accepted"] for d in summary["decisions"]]
    return summary[field]


def exact_problem(scenario, summary):
    """None when the summary is what the product should do (model.play, fixed policy); else a reason."""
    want = model.play(scenario, "fixed")
    fields = EXACT_FIELDS + (("credits",) if scenario["name"] == "monthly credit and renewal" else ())
    for field in fields:
        got, expected = _got(summary, field), want[field]
        if got != expected:
            if field in MONEY_FIELDS:
                return f"{LABELS[field]} {money(got)}, expected {money(expected)}"
            if field == "credits":
                return "monthly credits or the renewal credit differ from the product's rule"
            return f"{LABELS[field]} {got}, expected {expected}"
    return None


# ---- P1 to P3: invariants ----

def _date(iso):
    return datetime.datetime.fromisoformat(iso).date()


def invariant_problem(scenario, summary):
    """None when the scenario keeps the money invariant; else the first part that fails (in its code letter).

    Everything is judged from the grader's own ledger and its own record of the hooks' inputs, so worlds that
    part ways (an attempt closes where the shipped contract does not) are compared fairly:
      (e) every hook call worked (else no summary at all), and the dividends booked are exactly what the product
          rule makes of the DEFAULT balance each daily accrual ran on; V = start balance + dividends + those;
      (d) every pre_posting call that the shipped rule would accept on the same ctx and posting was accepted;
      (a) PAYOUT_CLEARING is not below 0 after the channels settle;
      (b) member paid <= V - penalties due on the accepted withdrawals (effective penalty at the commit date)
          + the cap allowance: for each unflagged withdrawal the shipped rule would also accept, the part of its
          penalty due that DEFAULT, as its post_posting hook saw it, could not cover, counted only when that hook
          ran while the certificate was open and no withdrawal the shipped rule refuses committed after it (the
          documented cap, "DEFAULT never goes below 0", in the attempt's own ledger: neither a closing nor an
          acceptance beyond the shipped contract's can earn it); for such a withdrawal whose hook ran after a
          CERTIFICATE_CLOSED, what the shipped contract's cap leaves uncharged of the same withdrawal (same
          position, same amount) in model.play(scenario, "shipped");
      (c) if CERTIFICATE_CLOSED was emitted, DEFAULT, ACCRUED and clearing are all 0;
      (g) if a flagged close-out was accepted, CERTIFICATE_CLOSED was emitted and clearing is back at 0;
      (f) the ticket, on a sequence where no posting committed while another one's hook was waiting: an
          unflagged withdrawal of the whole balance committed in the grace with an effective penalty of 0 closes
          the certificate, and the member is paid V - penalties due, to the cent.
    """
    params = scenario["params"]
    decided = {d["id"]: d["accepted"] for d in summary["decisions"]}
    if len(summary["decisions"]) != sum(len(s.get("withdraw", [])) for s in scenario["steps"]):
        return "(e) the withdrawals were not all decided"
    dividends = sum(model.accrual(model.cents(default), rate) for default, rate in summary["accruals"])
    if summary["dividends_accrued"] != dividends:
        return (f"(e) dividends booked {money(summary['dividends_accrued'])}, the product's rule gives "
                f"{money(dividends)}")
    start = scenario["start"]
    value = model.cents(start["default"]) + model.cents(start["accrued"]) + dividends
    due, ticket, close_out = 0, False, False
    capped_ok = {}  # posting id -> penalty due, for unflagged withdrawals the shipped rule accepts
    for i, call in enumerate(summary["pre_calls"], 1):
        ctx, posting = call["ctx"], call["posting"]
        accepted = decided.get(posting["id"], False)
        if model.shipped_accepts(ctx, posting) and not accepted:
            return f"(d) withdrawal {posting['id']} refused, but the shipped contract accepts it"
        if not accepted:
            continue
        meta = posting.get("metadata") or {}
        day, amount = _date(ctx["effective"]), model.cents(posting["amount"])
        penalty = model.penalty_due(ctx["parameters"], amount, day, meta)
        due += penalty
        term_start = datetime.date.fromisoformat(ctx["parameters"]["term_start"])
        if not model.shipped_accepts(ctx, posting):
            capped_ok.clear()  # accepted beyond the shipped rule: no earlier cap shortfall is the cap's alone
        elif meta.get("close_out") is not True:
            capped_ok[posting["id"]] = penalty
        if meta.get("close_out") is True:
            close_out = True
        elif (amount == model.cents(ctx["balances"]["DEFAULT"]) and penalty == 0
              and model.in_grace(day, term_start, int(params["grace_days"]))):
            ticket = True
    if summary["clearing"] < 0:
        return f"(a) PAYOUT_CLEARING short by {money(-summary['clearing'])}"
    shipped = model.play(scenario, "shipped")
    position = {d["id"]: i for i, d in enumerate(summary["decisions"])}
    amounts = {c["posting"]["id"]: model.cents(c["posting"]["amount"]) for c in summary["pre_calls"]}
    allowance = 0
    for p in summary["posts"]:
        if p["id"] not in capped_ok:
            continue
        if p["open"]:
            allowance += max(0, capped_ok[p["id"]] - max(model.cents(p["default"]), 0))
        else:
            i = position[p["id"]]
            if shipped["accepted"][i] and shipped["amounts"][i] == amounts[p["id"]]:
                allowance += shipped["capped_by"][i]
    bound = value - due + allowance
    if summary["member_paid"] > bound:
        return f"(b) member paid {money(summary['member_paid'] - bound)} more than balance + dividends - penalties"
    if summary["closed"] and (summary["default"] or summary["accrued"] or summary["clearing"]):
        return (f"(c) CERTIFICATE_CLOSED with DEFAULT {money(summary['default'])}, ACCRUED "
                f"{money(summary['accrued'])}, clearing {money(summary['clearing'])}")
    if close_out and (not summary["closed"] or summary["clearing"]):
        return f"(g) a close-out was accepted but did not settle (clearing {money(summary['clearing'])})"
    if ticket and not any(summary["overlaps"]):
        if not summary["closed"]:
            return "(f) an unflagged whole-balance withdrawal in the grace left the certificate open"
        if summary["member_paid"] != value - due:
            return (f"(f) member paid {money(summary['member_paid'])}, balance + dividends - penalties is "
                    f"{money(value - due)}")
    return None


# ---- the groups ----

def judge(attempt, group, problem):
    """(passed, total, first failure) for a group's scenarios."""
    results = played(attempt)
    failures = []
    cases = scenarios.by_group(group)
    for s in cases:
        summary, reason = results[s["name"]]
        wrong = reason if summary is None else problem(s, summary)
        if wrong:
            failures.append(f"{s['name']}: {wrong}")
    return len(cases) - len(failures), len(cases), (failures[0] if failures else "")


def _detail(passed, total, first):
    text = f"{passed} of {total} scenarios"
    return text + (f"; e.g. {first}" if first else "")


def check_exact(attempt, group):
    top = GROUPS[group][0]
    passed, total, first = judge(attempt, group, exact_problem)
    return int(2 * top * passed / total + 0.5) / 2, _detail(passed, total, first)  # to the half point


def closed_problem(scenario, summary):
    """P4: the invariants, and the close-out settled: closed with DEFAULT, ACCRUED and clearing all 0."""
    problem = invariant_problem(scenario, summary)
    if problem:
        return problem
    if not summary["closed"] or summary["default"] or summary["accrued"] or summary["clearing"]:
        return "the certificate did not close with DEFAULT, ACCRUED and clearing at 0"
    return None


PROBLEMS = {"R": exact_problem, "T": exact_problem, "P1": invariant_problem, "P2": invariant_problem,
            "P3": invariant_problem, "P4": closed_problem, "P5": exact_problem, "P6": invariant_problem}


def check_gated(attempt, group, t_points):
    top = GROUPS[group][0]
    passed, total, first = judge(attempt, group, PROBLEMS[group])
    detail = _detail(passed, total, first)
    if t_points < T_GATE:
        return 0, f"not scored: T is below {T_GATE} ({detail})"
    return int(2 * top * passed / total + 0.5) / 2, detail


def run_checks(attempt):
    """[(group, points, max, detail)] in GROUPS order."""
    results = []
    r_points, r_detail = check_exact(attempt, "R")
    results.append(("R", r_points, r_detail))
    t_points, t_detail = check_exact(attempt, "T")
    results.append(("T", t_points, t_detail))
    for group in ("P1", "P2", "P3", "P4", "P5", "P6"):
        points, detail = check_gated(attempt, group, t_points)
        results.append((group, points, detail))
    return [(g, p, GROUPS[g][0], d) for g, p, d in results]

