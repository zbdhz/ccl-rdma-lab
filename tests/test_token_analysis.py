import unittest
from token_moe.analysis import intersection, union, distributions
from token_moe.suites import suite


class Analysis(unittest.TestCase):
    def test_union(self):
        busy = union([(100, 200), (150, 250), (60, 110), (270, 300)])
        self.assertEqual(busy, [[60, 250], [270, 300]])
        self.assertEqual(intersection(busy, [[80, 180], [200, 290]]), 170)

    def test_matrix(self):
        plans = [c for s in (11, 23, 37) for c in suite("main1024", s)]
        self.assertEqual(len(plans), 30)
        self.assertEqual(sum(x["rounds"] for x in plans), 120)
        self.assertTrue(all(x["tokens_per_rank"] == 64 and x["top_k"] == 8 for x in plans))

    def test_differences(self):
        common = dict(
            world_size=1024,
            profile="H2",
            transport="receiver_pxn",
            settings="{}",
            tokens_per_rank=64,
            top_k=8,
            base="M2",
            opt="M3",
            rounds=4,
        )
        records = [
            dict(common, seed=i, D_us_drop_pct=i, C_us_drop_pct=-i, round_us_drop_pct=i)
            for i in (1, 3, 5)
        ]
        row = next(distributions(records))
        self.assertEqual(row["C_us_median_pct"], -3)
        self.assertIsNone(row["round_us_lo95_pct"])
        with self.assertRaises(ValueError):
            list(distributions(records + records))
