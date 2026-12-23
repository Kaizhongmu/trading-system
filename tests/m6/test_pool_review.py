"""S39 sensitivity starts with actual active forecasts, never with warmup fallback."""
from unittest import TestCase

from trading_system import pool_review


def entry(i,delta):
    sides = {k:dict(log_sum=delta if k=="mix" else 0.) for k in ("matched","joint","mix")}
    return dict(day=str(i).zfill(3),n=1,side=sides,trained=True)


class PoolReview(TestCase):
    def test_no_fallback_or_missing_credit(self):
        rows = [dict(entry(i,-1.),trained=False) for i in range(5)]
        rows += [entry(i*2,-.01-i/10000) for i in range(5,15)]
        rows.insert(-1,dict(entry(27,0),n=0,trained=False))
        rows.append(dict(entry(29,0),n=0,trained=False))
        result = pool_review._review(rows)
        self.assertEqual(result[4]["matched"]["active_days"],0)
        self.assertFalse(result[-3]["matched"]["eligible"])
        self.assertTrue(result[-2]["matched"]["alert"])
        self.assertFalse(result[-1]["matched"]["alert"])

    def test_final_date_change_does_not_change_prefix(self):
        rows = [entry(i,-.01-i/10000) for i in range(11)]
        output = pool_review._review(rows)
        altered = pool_review._review(rows[:-1]+[entry(10,10.)])
        self.assertEqual(output[:-1],altered[:-1])
        self.assertTrue(output[-1]["joint"]["alert"])
        self.assertFalse(altered[-1]["joint"]["alert"])
