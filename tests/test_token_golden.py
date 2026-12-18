import tempfile
import unittest
from pathlib import Path
from token_moe.routes import resolve, routes, ROOT
from token_moe.oracle import reference, verify_result
from token_moe.topology import topology


class Golden(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)

    def one(self, profile="G1", transport="receiver_pxn"):
        self.c = resolve(
            world_size=12 if profile == "GM" else 8,
            profile=profile,
            transport=transport,
            tokens_per_rank=1,
            rounds=1,
        )
        routes(self.d, self.c)
        return list(reference(self.d, self.c))[0][-1]

    def test_g1(self):
        groups = self.one()
        self.assertEqual(groups, {("local", 0): (3, 3), ("pxn", 4): (12, 12)})
        verify_result(groups, 15, 15, 4)
        with self.assertRaises(ValueError):
            verify_result(groups, 15, 14, 4)
        self.assertEqual(self.c["dispatch_bytes"], 7208)
        self.assertEqual(
            self.one(transport="direct"),
            {("local", 0): (3, 3), ("direct", 4): (4, 4), ("direct", 5): (8, 8)},
        )
        self.assertEqual(self.one("GL"), {("local", 0): (15, 15)})
        self.assertEqual(
            self.one("GM", "mixed"),
            {("local", 0): (1, 1), ("pxn", 4): (6, 6), ("direct", 8): (8, 8)},
        )

    def test_corrupt(self):
        self.one()
        path = self.d / "routes.csv"
        lines = path.read_text().splitlines()
        for last in ["", lines[-2], lines[-1].replace(",5,5,", ",5,6,")]:
            path.write_text("\n".join(lines[:-1] + [last]))
            with self.assertRaises(ValueError):
                list(reference(self.d, self.c))

    def test_g2(self):
        for b in (7, 8):
            sizes = [min(b - i, 2) * 7240 for i in range(0, b, 2)]
            if b == 7:
                self.assertEqual(sizes, [14480] * 3 + [7240])
            for rotating in (0, 1):
                loads = [0] * 4
                for seq in range(4):
                    for i, size in enumerate(sizes):
                        loads[(rotating * seq + i) % 4] += size
                self.assertEqual(
                    loads, [b * 7240] * 4 if rotating or b == 8 else [57920] * 3 + [28960]
                )

    def test_g3(self):
        def first(h, targets):
            return min(targets, key=lambda x: (x - h) % 4)

        self.assertEqual([first(h, set(range(4)) - {h}) for h in range(4)], [1, 2, 3, 0])
        self.assertEqual(first(0, {2, 3}), 2)
        tasks = [(1, False), (2, True), (1, True)]
        self.assertEqual(
            sorted((t for t in tasks if t[0] <= 1), key=lambda t: not t[1]), [(1, True), (1, False)]
        )

    def test_fabric(self):
        for policy, header in [
            ("S0", "1176 8 128 24 2176 A100"),
            ("M3", "1248 8 128 96 5632 A100"),
        ]:
            topology(self.d, resolve(world_size=1024, policy=policy), ROOT)
            self.assertEqual((self.d / "topology.txt").read_text().splitlines()[0], header)
        with self.assertRaises(ValueError):
            topology(self.d, resolve(world_size=1024, buffer_mib=1), ROOT)
