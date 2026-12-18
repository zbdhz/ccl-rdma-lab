"""Tamper with a private copy of the output, keeping the simulator artifacts intact."""
import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from token_moe.oracle import validate
from token_moe.runner import ROOT,execute,resolve


@unittest.skipUnless((ROOT / "SimAI/bin/SimAI_simulator").is_file(), "build SimAI first")
class Negative(unittest.TestCase):
    def test_corrupt_attempts(self):
        run = execute(resolve(world_size=8,profile="G2",top_k=8,tokens_per_rank=7,
                              rounds=4,policy="M3"))
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "replay"
            shutil.copytree(run,d)
            self.assertEqual(validate(d)["status"],"PASS")
            path = d/"chunks.csv"
            with path.open() as f:
                rows = list(csv.reader(f))
            for column,value in ((2,"7"),(3,"7"),(8,"1|1"),(12,"0"),(15,"0"),(17,"1"),(20,"4")):
                with self.subTest(column=column):
                    changed = [row[:] for row in rows]
                    row = next(r for r in changed if r[1]=="D" and r[6]=="0")
                    row[column] = value
                    with path.open("w") as f:
                        csv.writer(f).writerows(changed)
                    with self.assertRaises((ValueError,KeyError)):
                        validate(d)
