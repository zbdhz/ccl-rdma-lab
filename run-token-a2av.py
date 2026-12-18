#!/usr/bin/env python3
import argparse
import json
import time
import unittest
from pathlib import Path

from token_moe.routes import ROOT, OUT, resolve, plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check", "plan", "run", "report"])
    parser.add_argument("--suite", default="golden")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--seeds", nargs="+", type=int, default=[11])
    parser.add_argument("--jobs", type=int, choices=[1], default=1)
    parser.add_argument("--manifest", type=Path, default=OUT / "batch.json")
    args = parser.parse_args()
    if args.command == "check":
        tests = unittest.defaultTestLoader.discover(str(ROOT / "tests"), "test_token_*.py")
        return not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful()
    if args.command == "plan":
        c = resolve(**json.loads(args.config.read_text()))
        d = OUT / f"plan-{time.time_ns()}"
        plan(d, c)
        print(d)
        return 0
    from token_moe.runner import run

    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
