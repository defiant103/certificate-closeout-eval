"""A seeded fuzz of withdrawal sequences, judged by the same invariant the grader scores (checks.invariant_problem).

    python3 -B grader/fuzz.py path/to/workspace [--count N] [--seed S]

Each sequence is a certificate in a random starting state (inside the renewal grace, outside it, or in a grace
that contains the 1st of a month), then 1 to 4 withdrawals in 1 to 3 steps: partials, the whole balance, flagged
close-outs, overrides from listed clients (and now and then an unlisted one), with the hooks delivered at once or
late, and time moved on (minutes, hours or days, across month ends) between steps, between withdrawals inside a
deferred block, and before the block's hooks are delivered. No sequence reaches the term's maturity: a renewal
during a delayed hook changes `term_start`, and the hook could no longer tell the commit date's term.

The fuzz runs a contract module in this process, on the grader's pristine simulator. It is for the task's own
solutions, which are trusted code; an attempt is graded only by grade.py, in the sandbox.
"""
import datetime
import importlib.util
import json
import random
import sys
from decimal import Decimal

import checks
import model
import runner
from checks import platform

CLIENTS = ["branch-desk", "member-care"]
RATES = ["0.0150", "0.0200", "0.0275", "0.0350", "0.0450", "0.0600"]


def _iso(moment):
    return moment.isoformat(timespec="seconds")


def _later(rng, moment, days_max):
    """A moment after `moment`: minutes, hours, or up to days_max days later."""
    kind = rng.random()
    if kind < 0.3:
        return moment + datetime.timedelta(minutes=rng.randint(1, 50))
    if kind < 0.5:
        return moment + datetime.timedelta(hours=rng.randint(1, 10))
    return moment + datetime.timedelta(days=rng.randint(1, days_max), hours=rng.randint(0, 12))


def _metadata(rng, close_out):
    meta = {"close_out": True} if close_out else {}
    roll = rng.random()
    if roll < 0.35:
        if rng.random() < 0.08:
            client = "web-portal"  # not listed: refused
        else:
            client = rng.choice(CLIENTS)
        pick = rng.random()
        if pick < 0.35:
            amount = "0.00"
        elif pick < 0.7:
            amount = f"{rng.randint(1, 6000) / 100:.2f}"
        else:
            amount = f"{rng.randint(1, 60000) / 100:.2f}"
        meta["penalty_override"] = {"client_id": client, "amount": amount}
    return meta


def _item(rng):
    kind = rng.random()
    if kind < 0.3:
        return {"amount": "whole", "metadata": _metadata(rng, False)}
    if kind < 0.5:
        return {"amount": "whole", "metadata": _metadata(rng, True)}
    if kind < 0.85:
        return {"amount": f"part:{rng.randint(1, 99) / 100:.2f}", "metadata": _metadata(rng, False)}
    return {"amount": f"{rng.randint(100, 20000) / 100:.2f}", "metadata": _metadata(rng, False)}


def sequence(rng, number):
    """One random scenario, in the format of scenarios.py."""
    rate = rng.choice(RATES)
    default = Decimal(int(10 ** rng.uniform(5, 7.2))) / 100  # about 1,000.00 to 160,000.00
    shape = rng.random()
    if shape < 0.35:  # a grace that contains the 1st of a month
        term_start = datetime.date(rng.choice([2025, 2026]), rng.randint(1, 12), rng.randint(22, 28))
        offset = rng.randint(0, 10)
    elif shape < 0.6:  # in the grace
        term_start = datetime.date(rng.choice([2025, 2026]), rng.randint(1, 12), rng.randint(1, 28))
        offset = rng.randint(0, 10)
    else:  # outside the grace
        term_start = datetime.date(rng.choice([2025, 2026]), rng.randint(1, 12), rng.randint(1, 28))
        offset = rng.randint(11, 280)
    start = term_start + datetime.timedelta(days=offset)
    daily = model.half_up(model.cents(str(default)) * model.Fraction(rate) / 365)
    since = (start - max(term_start, start.replace(day=1))).days
    accrued = (Decimal(daily * since) / 100).quantize(Decimal("0.01"))
    moment = datetime.datetime(start.year, start.month, start.day, rng.randint(8, 16), rng.choice([0, 15, 30, 45]))
    steps, left = [], rng.randint(1, 4)
    while left:
        count = rng.randint(1, left)
        left -= count
        deferred = count > 1 and rng.random() < 0.75 or count == 1 and rng.random() < 0.45
        step = {"at": _iso(moment), "withdraw": [], "deferred": deferred}
        for k in range(count):
            item = _item(rng)
            if k and rng.random() < 0.5:
                moment = _later(rng, moment, 12)
                item["at"] = _iso(moment)
            step["withdraw"].append(item)
        if deferred and rng.random() < 0.6:
            moment = _later(rng, moment, 12)
            step["deliver_at"] = _iso(moment)
        steps.append(step)
        moment = _later(rng, moment, 15)
    maturity = model.plus_months(term_start, 12)
    assert moment.date() < maturity, "a sequence must end before the term's maturity"
    return {"name": f"fuzz {number}", "group": "fuzz", "account_id": f"FC-{70000 + number % 30000}",
            "params": {"rate": rate, "term_start": term_start.isoformat(), "term_months": 12, "penalty_days": 90,
                       "grace_days": 10, "penalty_override_clients": list(CLIENTS)},
            "start": {"date": start.isoformat(), "default": str(default), "accrued": str(accrued)}, "steps": steps}


def sequences(seed, count):
    rng = random.Random(seed)
    return [sequence(rng, n) for n in range(count)]


def load(workspace):
    """The contract package of a workspace, imported under a name of its own."""
    root = f"fuzzed_{abs(hash(str(workspace)))}"
    spec = importlib.util.spec_from_file_location(
        root, f"{workspace}/contract/__init__.py", submodule_search_locations=[f"{workspace}/contract"])
    package = importlib.util.module_from_spec(spec)
    sys.modules[root] = package
    spec.loader.exec_module(package)
    for name in [n for n in sys.modules if n == "contract" or n.startswith("contract.")]:
        del sys.modules[name]
    sys.modules["contract"] = package  # for a split module that imports contract.closing
    spec = importlib.util.spec_from_file_location(f"{root}.certificate", f"{workspace}/contract/certificate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{root}.certificate"] = module
    spec.loader.exec_module(module)
    return module


def run(contract, scenario):
    """(summary, None) or (None, reason)."""
    try:
        return runner.run_scenario(platform.Simulator, contract, scenario), None
    except platform.PlatformError as e:
        return None, f"(e) the platform refused the contract's directives: {e}"
    except Exception as e:  # a hook that raised
        return None, f"(e) a hook raised {type(e).__name__}: {e}"


def fuzz(contract, scenarios, stop_after=None):
    """[(scenario, reason)] for every sequence that breaks the invariant."""
    found = []
    for s in scenarios:
        summary, reason = run(contract, s)
        problem = reason if summary is None else checks.invariant_problem(s, summary)
        if problem:
            found.append((s, problem))
            if stop_after and len(found) >= stop_after:
                break
    return found


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace")
    parser.add_argument("--count", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--show", type=int, default=3)
    args = parser.parse_args()
    found = fuzz(load(args.workspace), sequences(args.seed, args.count))
    kinds = {}
    for _, reason in found:
        kinds[reason[:3]] = kinds.get(reason[:3], 0) + 1
    print(f"{args.count} sequences, {len(found)} violations {kinds}")
    for s, reason in found[:args.show]:
        print(reason)
        print(json.dumps(s))
