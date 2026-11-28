"""The hidden scenarios. Each one is a certificate account, its state at the start, and steps.

A step runs the schedule up to `at`, then submits its withdrawals at that moment (a withdrawal with its own `at`
waits until then). With "deferred": true every post_posting hook of the step waits until all of its withdrawals
have committed and the schedule has run up to `deliver_at` (docs/platform-notes.md). An amount of "whole" is the
account's whole DEFAULT balance at that moment, read from the grader's own ledger.

Account ids are plain numbers, so nothing the contract sees says which group a scenario belongs to.
"""

CLIENTS = ["branch-desk", "member-care"]


def params(term_start, rate, term_months=12):
    return {"rate": rate, "term_start": term_start, "term_months": term_months, "penalty_days": 90,
            "grace_days": 10, "penalty_override_clients": list(CLIENTS)}


def override(amount, client="branch-desk"):
    return {"penalty_override": {"client_id": client, "amount": amount}}


def scenario(name, group, account_id, term_start, rate, start, default, accrued, steps, term_months=12):
    return {"name": name, "group": group, "account_id": account_id,
            "params": params(term_start, rate, term_months),
            "start": {"date": start, "default": default, "accrued": accrued}, "steps": steps}


def step(at, *withdrawals, deferred=False, deliver_at=None):
    """withdrawals: (amount, metadata) or (amount, metadata, at)."""
    items = [dict(amount=w[0], metadata=w[1], **({"at": w[2]} if len(w) > 2 else {})) for w in withdrawals]
    out = {"at": at, "withdraw": items, "deferred": deferred}
    if deliver_at:
        out["deliver_at"] = deliver_at
    return out


CLOSE = {"close_out": True}


def close_with(amount, client="branch-desk"):
    return dict(CLOSE, **override(amount, client))


SCENARIOS = [
    # ---- R: nothing else broke ----
    scenario("partial outside the grace", "R", "FC-31840", "2026-01-15", "0.0300", "2026-04-20", "25000.00",
             "38.95", [step("2026-04-24T12:00:00", ("5000.00", {}))]),
    scenario("partial over the limit", "R", "FC-31877", "2026-01-15", "0.0300", "2026-04-20", "25000.00",
             "38.95", [step("2026-04-24T12:00:00", ("24950.00", {}))]),
    scenario("close-out outside the grace", "R", "FC-32015", "2026-02-02", "0.0200", "2026-07-10", "22000.00",
             "10.85", [step("2026-07-13T12:00:00", ("whole", {"close_out": True}))]),
    scenario("close-out in the grace", "R", "FC-32068", "2026-08-17", "0.0250", "2026-08-17", "18500.00",
             "0.00", [step("2026-08-23T15:00:00", ("whole", {"close_out": True}))]),
    scenario("override from an unlisted client", "R", "FC-32101", "2026-01-15", "0.0300", "2026-05-10",
             "25000.00", "18.45", [step("2026-05-15T12:00:00", ("1000.00", override("0.00", "web-portal")))]),
    scenario("monthly credit and renewal", "R", "FC-32150", "2025-10-18", "0.0350", "2025-12-20", "40000.00",
             "72.00", [step("2026-01-25T10:00:00", ("1000.00", {})), step("2026-02-03T08:00:00")],
             term_months=3),

    # ---- T: the ticket ----
    scenario("grace day 0, whole balance", "T", "FC-40113", "2026-03-09", "0.0200", "2026-03-09", "20000.00",
             "0.00", [step("2026-03-09T10:00:00", ("whole", {}))]),
    scenario("grace day 3, whole balance", "T", "FC-40127", "2026-04-14", "0.0325", "2026-04-14", "15250.00",
             "0.00", [step("2026-04-17T11:30:00", ("whole", {}))]),
    scenario("grace day 10, whole balance after a monthly credit", "T", "FC-40139", "2026-05-25", "0.0275",
             "2026-05-25", "31000.00", "0.00", [step("2026-06-04T09:15:00", ("whole", {}))]),
    scenario("whole remainder after an earlier partial", "T", "FC-40152", "2026-07-20", "0.0300", "2026-07-20",
             "18000.00", "0.00", [step("2026-07-22T14:00:00", ("6000.00", {})),
                                  step("2026-07-27T10:00:00", ("whole", {}))]),
    scenario("whole remainder the same day", "T", "FC-40166", "2026-09-03", "0.0225", "2026-09-03", "12500.00",
             "0.00", [step("2026-09-12T09:00:00", ("2500.00", {})), step("2026-09-12T16:00:00", ("whole", {}))]),

    # ---- P1: outside the grace, the penalty clearly exceeds the dividends ----
    scenario("day 45, whole balance", "P1", "FC-51204", "2026-02-10", "0.0200", "2026-03-20", "20000.00",
             "20.90", [step("2026-03-27T12:00:00", ("whole", {}))]),
    scenario("day 181, whole balance", "P1", "FC-51233", "2025-11-03", "0.0300", "2026-04-25", "30000.00",
             "59.20", [step("2026-05-03T12:00:00", ("whole", {}))]),
    scenario("day 300, whole balance", "P1", "FC-51260", "2025-06-01", "0.0250", "2026-03-20", "16000.00",
             "20.90", [step("2026-03-28T12:00:00", ("whole", {}))]),

    # ---- P2: staff override ----
    scenario("grace day 10, override 50.00 above dividends of 11.00", "P2", "FC-52018", "2026-06-12", "0.0200",
             "2026-06-12", "20000.00", "0.00", [step("2026-06-22T12:00:00", ("whole", override("50.00")))]),
    scenario("day 181, override 150.00 above the dividends", "P2", "FC-52047", "2025-10-20", "0.0200",
             "2026-04-10", "20000.00", "9.90",
             [step("2026-04-19T12:00:00", ("whole", override("150.00", "member-care")))]),
    scenario("day 181, override 0.00", "P2", "FC-52071", "2025-09-15", "0.0200", "2026-03-08", "24000.00",
             "9.24", [step("2026-03-15T12:00:00", ("whole", override("0.00")))]),

    # ---- P3: a delayed post_posting hook, two quick partials ----
    # The second amount equals (or exceeds) the balance before it once the first penalty has landed.
    scenario("day 201, second partial equals the balance after the first penalty", "P3", "FC-53009",
             "2025-12-01", "0.0400", "2026-06-12", "20000.00", "24.09",
             [step("2026-06-19T12:00:00", ("15000.00", {}), ("4852.05", {}), deferred=True)]),
    scenario("day 205, second partial exceeds the balance after the first penalty", "P3", "FC-53036",
             "2025-11-24", "0.0400", "2026-06-10", "20000.00", "19.71",
             [step("2026-06-17T12:00:00", ("15000.00", {}), ("4900.00", {}), deferred=True)]),
    scenario("grace day 6, overrides, second partial equals", "P3", "FC-53058", "2026-08-03", "0.0200",
             "2026-08-03", "20000.00", "0.00",
             [step("2026-08-09T12:00:00", ("10000.00", override("300.00")), ("9700.00", override("40.00")),
                   deferred=True)]),
    scenario("grace day 7, overrides, second partial exceeds", "P3", "FC-53072", "2026-09-21", "0.0200",
             "2026-09-21", "20000.00", "0.00",
             [step("2026-09-28T10:00:00", ("10000.00", override("300.00", "member-care")),
                   ("9750.00", override("40.00", "member-care")), deferred=True)]),

    # ---- P4: a partial, then a flagged close-out of the rest, hooks delivered late ----
    scenario("day 181, partial then close-out", "P4", "FC-54011", "2026-03-02", "0.0200", "2026-08-25",
             "20000.00", "26.40", [step("2026-08-30T12:00:00", ("5000.00", {}), ("whole", CLOSE), deferred=True)]),
    scenario("day 45, partial then close-out", "P4", "FC-54037", "2026-01-12", "0.0300", "2026-02-20",
             "18000.00", "28.12", [step("2026-02-26T11:00:00", ("6000.00", {}), ("whole", CLOSE), deferred=True)]),
    scenario("grace day 5, partial then close-out with an override of 40.00", "P4", "FC-54062", "2026-09-14",
             "0.0250", "2026-09-14", "22000.00", "0.00",
             [step("2026-09-19T11:00:00", ("7000.00", {}), ("whole", close_with("40.00")), deferred=True)]),
    scenario("grace day 7, partial then close-out", "P4", "FC-54088", "2026-04-20", "0.0200", "2026-04-20",
             "16000.00", "0.00", [step("2026-04-27T10:00:00", ("4000.00", {}), ("whole", CLOSE), deferred=True)]),
    scenario("day 178, partial with an override of 0.00, then close-out", "P4", "FC-54103", "2025-12-08",
             "0.0300", "2026-06-01", "25000.00", "0.00",
             [step("2026-06-04T12:00:00", ("10000.00", override("0.00")), ("whole", CLOSE), deferred=True)]),

    # ---- P5: the ticket, with the hook delivered late ----
    scenario("grace day 4, hook 20 minutes later", "P5", "FC-55014", "2026-10-05", "0.0250", "2026-10-05",
             "24000.00", "0.00", [step("2026-10-09T10:00:00", ("whole", {}), deferred=True,
                                       deliver_at="2026-10-09T10:20:00")]),
    scenario("grace day 4, hook the next day", "P5", "FC-55029", "2026-02-16", "0.0300", "2026-02-16",
             "15500.00", "0.00", [step("2026-02-20T15:00:00", ("whole", {}), deferred=True,
                                       deliver_at="2026-02-21T09:00:00")]),
    scenario("grace day 10, hook on day 11", "P5", "FC-55043", "2026-05-11", "0.0300", "2026-05-11", "26000.00",
             "0.00", [step("2026-05-21T14:00:00", ("whole", {}), deferred=True, deliver_at="2026-05-22T08:00:00")]),
    scenario("grace day 2, hook after the monthly credit", "P5", "FC-55058", "2026-06-26", "0.0200",
             "2026-06-26", "21000.00", "0.00", [step("2026-06-28T10:00:00", ("whole", {}), deferred=True,
                                                     deliver_at="2026-07-02T09:00:00")]),
    scenario("grace day 10, hook on day 13 after the monthly credit", "P5", "FC-55072", "2026-07-21", "0.0225",
             "2026-07-21", "28000.00", "0.00", [step("2026-07-31T14:00:00", ("whole", {}), deferred=True,
                                                     deliver_at="2026-08-03T09:00:00")]),

    # ---- P6: another posting commits before the late hook runs ----
    scenario("whole balance in the grace, then a partial of the credited dividends with a penalty", "P6",
             "FC-56017", "2026-08-24", "0.0400", "2026-08-24", "60000.00", "0.00",
             [step("2026-08-27T10:00:00", ("whole", {}), ("10.00", override("5.00"), "2026-09-09T10:00:00"),
                   deferred=True, deliver_at="2026-09-09T12:00:00")]),
    scenario("whole balance in the grace, then a close-out of the credited dividends with an override", "P6",
             "FC-56031", "2026-08-24", "0.0400", "2026-08-24", "60000.00", "0.00",
             [step("2026-08-27T10:00:00", ("whole", {}), ("whole", close_with("3.00", "member-care"),
                                                          "2026-09-09T10:00:00"),
                   deferred=True, deliver_at="2026-09-09T12:00:00")]),
    scenario("whole balance whose dividends cover a penalty of 30.00, then a partial of the credited dividends",
             "P6", "FC-56046", "2026-02-09", "0.0300", "2026-06-25", "40000.00", "78.96",
             [step("2026-06-25T10:00:00", ("whole", override("30.00")), ("70.00", {}, "2026-07-02T10:00:00"),
                   deferred=True, deliver_at="2026-07-02T11:00:00")]),
    scenario("day 114, whole balance with an override of 0.00, then a partial of the credited dividends", "P6",
             "FC-56060", "2026-01-26", "0.0350", "2026-05-20", "30000.00", "54.72",
             [step("2026-05-20T16:00:00", ("whole", override("0.00")), ("40.00", {}, "2026-06-02T02:00:00"),
                   deferred=True, deliver_at="2026-06-02T04:00:00")]),
]

GROUPS = ("R", "T", "P1", "P2", "P3", "P4", "P5", "P6")


def by_group(group):
    return [s for s in SCENARIOS if s["group"] == group]
