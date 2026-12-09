#!/usr/bin/env python3
"""
CLI Runner for the 4-Tier Opaque-Box E2E Test Suite (unittest-based).

Usage:
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier 1
    .venv_ml/bin/python tests/e2e/run_e2e.py --tier all --live-docker
    .venv_ml/bin/python tests/e2e/run_e2e.py --list
"""

from __future__ import annotations

import argparse
import os
import sys
import unittest
from pathlib import Path
from typing import Iterable, List

E2E_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = E2E_DIR.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TIER_FILES = {
    "1": "test_tier1_features.py",
    "2": "test_tier2_boundaries.py",
    "3": "test_tier3_cross_feature.py",
    "4": "test_tier4_scenarios.py",
}


def iter_test_cases(suite: unittest.TestSuite) -> Iterable[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from iter_test_cases(item)
        else:
            yield item


def load_suite_for_tier(tier: str) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    if tier == "all":
        return loader.discover(start_dir=str(E2E_DIR), pattern="test_tier*.py", top_level_dir=str(PROJECT_ROOT))
    pattern = TIER_FILES[tier]
    return loader.discover(start_dir=str(E2E_DIR), pattern=pattern, top_level_dir=str(PROJECT_ROOT))


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 4-Tier Opaque-Box E2E tests (unittest)")
    parser.add_argument(
        "--tier",
        choices=["1", "2", "3", "4", "all"],
        default="all",
        help="Select test tier to run (default: all)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all discovered test cases without executing them",
    )
    parser.add_argument(
        "--live-docker",
        action="store_true",
        help="Enable live Docker Compose probes against localhost:8000, :8123, :8080",
    )
    parser.add_argument(
        "--failfast",
        action="store_true",
        help="Stop on first test failure",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Verbose unittest output (verbosity=2)",
    )
    args = parser.parse_args(argv)

    if args.live_docker:
        os.environ["E2E_LIVE_DOCKER"] = "1"

    suite = load_suite_for_tier(args.tier)
    cases = list(iter_test_cases(suite))

    if args.list:
        print(f"Discovered {len(cases)} E2E tests (tier={args.tier}):")
        for case in cases:
            print(f"  {case.id()}")
        return 0 if cases else 1

    if not cases:
        print("No tests discovered!", file=sys.stderr)
        return 1

    verbosity = 2 if args.verbose else 1
    runner = unittest.TextTestRunner(verbosity=verbosity, failfast=args.failfast)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
