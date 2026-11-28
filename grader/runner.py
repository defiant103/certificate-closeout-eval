"""Play one scenario (see scenarios.py) on a platform simulator and return its ledger summary.

It imports nothing: the simulator class and the contract (the module itself, or the grader's HookProxy) are
passed in. In a real grade the simulator is the grader's pristine copy, running in the grader's own process.

The summary also carries what the checks need from the hooks' inputs, recorded on the grader's side before each
call goes out: every pre_posting call's ctx and posting with the platform's decision, the DEFAULT balance and rate
each daily ACCRUAL ran on, the DEFAULT balance each post_posting hook saw, and, per withdrawal, whether it committed while another posting's hook was
waiting.
"""
from decimal import ROUND_HALF_UP, Decimal


class _Recorder:
    """Stands in for the contract: passes every call on and keeps the inputs (plain data built by the grader)."""

    def __init__(self, contract):
        self._contract = contract
        self.pre = []  # {"ctx", "posting"} per pre_posting call
        self.accruals = []  # [DEFAULT, rate] per ACCRUAL call
        self.posts = []  # {"id", "default", "open"} per post_posting call: DEFAULT as the hook saw it, and whether
        self.closed = False  # no hook had emitted CERTIFICATE_CLOSED before it

    def pre_posting(self, ctx, posting):
        self.pre.append({"ctx": ctx, "posting": posting})
        return self._contract.pre_posting(ctx, posting)

    def post_posting(self, ctx, posting):
        self.posts.append({"id": posting.get("id"), "default": ctx["balances"]["DEFAULT"], "open": not self.closed})
        return self._seen(self._contract.post_posting(ctx, posting))

    def scheduled(self, ctx, event):
        if event.get("type") == "ACCRUAL":
            self.accruals.append([ctx["balances"]["DEFAULT"], ctx["parameters"]["rate"]])
        return self._seen(self._contract.scheduled(ctx, event))

    def _seen(self, result):
        if isinstance(result, (list, tuple)) and any(getattr(d, "event", None) == "CERTIFICATE_CLOSED"
                                                     for d in result):
            self.closed = True
        return result


def resolve_amount(spec, default):
    """'whole' is the whole DEFAULT; 'part:0.37' that share of it, half up to the cent and at least 0.01; anything
    else is the amount itself."""
    if spec == "whole":
        return str(default)
    if isinstance(spec, str) and spec.startswith("part:"):
        share = (Decimal(spec[5:]) * max(default, Decimal(0))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return str(max(share, Decimal("0.01")))
    return spec


def run_scenario(simulator_class, contract, scenario):
    start = scenario["start"]
    recorder = _Recorder(contract)
    sim = simulator_class(recorder, scenario["account_id"], scenario["params"], start=start["date"],
                          default=start["default"], accrued=start["accrued"])
    overlaps = []  # per withdrawal: True when it committed while another posting's hook was waiting

    def submit(item, waiting):
        if item.get("at"):
            sim.advance_to(item["at"])
        amount = resolve_amount(item["amount"], sim.balance("DEFAULT"))
        result = sim.withdraw(amount, metadata=item.get("metadata", {}))
        overlaps.append(bool(waiting))
        return result.accepted

    for step in scenario["steps"]:
        sim.advance_to(step["at"])
        items = step.get("withdraw", [])
        if step.get("deferred"):
            with sim.deferred():
                waiting = 0
                for item in items:
                    waiting += submit(item, waiting)
                if step.get("deliver_at"):
                    sim.advance_to(step["deliver_at"])
        else:
            for item in items:
                submit(item, 0)
            if step.get("deliver_at"):
                sim.advance_to(step["deliver_at"])
    summary = sim.summary()
    summary["pre_calls"] = recorder.pre
    summary["accruals"] = recorder.accruals
    summary["posts"] = recorder.posts
    summary["overlaps"] = overlaps
    return summary
