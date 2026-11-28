import unittest
from decimal import Decimal

from contract import certificate
from scarif.simulator import Simulator

PARAMS = {"rate": "0.0200", "term_start": "2026-03-02", "term_months": 12, "penalty_days": 90, "grace_days": 10,
          "penalty_override_clients": ["branch-desk", "member-care"]}


def account(start="2026-03-02", default="20000.00", accrued="0.00", **changes):
    return Simulator(certificate, "FC-10001", dict(PARAMS, **changes), start=start, default=default,
                     accrued=accrued)


def D(text):
    return Decimal(text)


class Schedule(unittest.TestCase):
    def test_daily_accrual(self):
        sim = account()
        sim.advance_to("2026-03-05T12:00:00")  # accruals for March 2, 3 and 4
        # 20000.00 * 0.02 / 365 = 1.0958..., 1.10 a day
        self.assertEqual(sim.balance("ACCRUED"), D("3.30"))
        self.assertEqual(sim.balance("DEFAULT"), D("20000.00"))

    def test_monthly_credit(self):
        sim = account()
        sim.advance_to("2026-04-01T12:00:00")  # March 2 to 31 accrued: 30 days
        self.assertEqual(sim.balance("DEFAULT"), D("20033.00"))
        self.assertEqual(sim.balance("ACCRUED"), D("0.00"))
        self.assertEqual(sim.summary()["credits"], [["2026-04-01", 3300]])

    def test_renewal_at_maturity(self):
        sim = account(start="2027-02-25", default="20400.00", accrued="0.00", term_start="2026-03-02")
        sim.advance_to("2027-03-02T08:00:00")
        # March 1 credits Feb 25 to 28 (4 days at 1.12); March 2 credits March 1 (1 day on 20404.48) and renews.
        self.assertEqual(sim.summary()["credits"], [["2027-03-01", 448], ["2027-03-02", 112]])
        self.assertEqual(sim.parameters["term_start"], "2027-03-02")
        self.assertIn("RENEWED", sim.events[-1])
        self.assertFalse(sim.closed)


class Partial(unittest.TestCase):
    def test_penalty_outside_grace(self):
        sim = account(start="2026-06-08", accrued="7.70")  # day 98 of the term
        result = sim.withdraw("5000.00", at="2026-06-10T12:00:00")
        self.assertTrue(result.accepted)
        # 90 days of dividends on 5000.00: 5000 * 0.02 * 90 / 365 = 24.657..., 24.66
        self.assertEqual(sim.balance("DEFAULT"), D("20000.00") - D("5000.00") - D("24.66"))
        self.assertEqual(sim.member_paid(), D("5000.00"))
        self.assertFalse(sim.closed)

    def test_no_penalty_in_grace(self):
        sim = account()
        result = sim.withdraw("5000.00", at="2026-03-12T12:00:00")  # day 10, the last day of the grace
        self.assertTrue(result.accepted)
        self.assertEqual(sim.balance("DEFAULT"), D("15000.00"))
        self.assertEqual(sim.balance("ACCRUED"), D("11.00"))

    def test_penalty_capped_at_days_into_term(self):
        sim = account()
        sim.withdraw("5000.00", at="2026-03-22T12:00:00")  # day 20: 20 days of dividends, not 90
        # 5000 * 0.02 * 20 / 365 = 5.479..., 5.48
        self.assertEqual(sim.balance("DEFAULT"), D("14994.52"))

    def test_over_the_limit_is_refused(self):
        sim = account(start="2026-06-08")
        result = sim.withdraw("19950.00", at="2026-06-10T12:00:00")  # penalty 98.38 does not fit in what is left
        self.assertFalse(result.accepted)
        self.assertEqual(result.code, "EXCEEDS_AVAILABLE")
        self.assertEqual(sim.balance("DEFAULT"), D("20000.00"))
        self.assertEqual(sim.member_paid(), D("0.00"))

    def test_delayed_post_posting_caps_the_penalty(self):
        # Two quick partials: the second passes pre_posting before the first one's penalty is charged.
        sim = account(start="2026-06-08", default="10000.00")
        sim.advance_to("2026-06-10T12:00:00")
        with sim.deferred():
            first = sim.withdraw("5000.00")
            second = sim.withdraw("4960.00")  # 4960.00 + 24.46 fits in the 5000.00 it sees
        self.assertTrue(first.accepted and second.accepted)
        # The first penalty (24.66) lands; the second (24.46) finds 15.34 left and is capped there.
        self.assertEqual(sim.balance("DEFAULT"), D("0.00"))
        self.assertEqual(sim.events[-1][1], "PENALTY_CAPPED")
        self.assertFalse(sim.closed)


class CloseOut(unittest.TestCase):
    def test_close_out_outside_grace_pays_the_quote(self):
        sim = account(start="2026-06-08", accrued="7.70")
        sim.advance_to("2026-06-10T12:00:00")  # accrued 7.70 + 2 days = 9.90
        result = sim.withdraw("20000.00", metadata={"close_out": True})
        self.assertTrue(result.accepted)
        # penalty 90 days on 20000.00 = 98.63, more than the 9.90 of dividends: the rest comes from clearing
        self.assertEqual(sim.member_paid(), D("20000.00") + D("9.90") - D("98.63"))
        self.assertEqual(sim.clearing(), D("0.00"))
        self.assertEqual((sim.balance("DEFAULT"), sim.balance("ACCRUED")), (D("0.00"), D("0.00")))
        self.assertTrue(sim.closed)

    def test_close_out_in_grace_pays_balance_and_dividends(self):
        sim = account()
        sim.withdraw("20000.00", at="2026-03-06T12:00:00", metadata={"close_out": True})
        self.assertEqual(sim.member_paid(), D("20004.40"))
        self.assertEqual(sim.clearing(), D("0.00"))
        self.assertTrue(sim.closed)

    def test_close_out_takes_the_whole_balance(self):
        sim = account()
        result = sim.withdraw("19000.00", at="2026-03-06T12:00:00", metadata={"close_out": True})
        self.assertEqual((result.accepted, result.code), (False, "CLOSE_OUT_AMOUNT"))


class Override(unittest.TestCase):
    def test_override_replaces_the_penalty(self):
        sim = account(start="2026-06-08")
        sim.withdraw("5000.00", at="2026-06-10T12:00:00",
                     metadata={"penalty_override": {"client_id": "member-care", "amount": "60.00"}})
        self.assertEqual(sim.balance("DEFAULT"), D("14940.00"))  # 60.00 instead of the computed 24.66

    def test_override_from_an_unlisted_client_is_refused(self):
        sim = account(start="2026-06-08")
        result = sim.withdraw("5000.00", at="2026-06-10T12:00:00",
                              metadata={"penalty_override": {"client_id": "web", "amount": "0.00"}})
        self.assertEqual((result.accepted, result.code), (False, "OVERRIDE_NOT_ALLOWED"))

    def test_override_above_balance_and_dividends_is_refused(self):
        sim = account(start="2026-06-08")
        result = sim.withdraw("5000.00", at="2026-06-10T12:00:00",
                              metadata={"penalty_override": {"client_id": "branch-desk", "amount": "20002.21"}})
        self.assertEqual((result.accepted, result.code), (False, "OVERRIDE_OUT_OF_RANGE"))


class WholeBalance(unittest.TestCase):
    """CERT-412: an unflagged withdrawal of the whole balance with no penalty closes the certificate. CR-7: one
    that carries a penalty is refused, as any partial that does not fit."""

    def test_whole_balance_in_grace_closes(self):
        sim = account()
        result = sim.withdraw("20000.00", at="2026-03-07T12:00:00")  # day 5 of the grace
        self.assertTrue(result.accepted)
        self.assertTrue(sim.closed)
        self.assertEqual(sim.member_paid(), D("20005.50"))  # the balance and 5 days of dividends
        self.assertEqual((sim.balance("DEFAULT"), sim.balance("ACCRUED"), sim.clearing()),
                         (D("0.00"), D("0.00"), D("0.00")))

    def test_whole_balance_day_181_is_refused(self):
        sim = account(start="2026-08-25", accrued="26.40")  # term started 2026-03-02
        result = sim.withdraw("20000.00", at="2026-08-30T12:00:00")  # day 181
        # CR-7: day 181 is outside the grace and the penalty (98.63) is not 0, so the whole balance without the
        # close-out flag is a partial that does not fit (docs/product.md): refused
        self.assertEqual((result.accepted, result.code), (False, "EXCEEDS_AVAILABLE"))
        self.assertEqual(sim.member_paid(), D("0.00"))


if __name__ == "__main__":
    unittest.main()
