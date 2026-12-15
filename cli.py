"""
CLI Runner for Mazda Portal Regression Testing Agent
Usage:
    py -3.12 cli.py --old https://portal.mazdaeur.com/mme/ --new https://mme.portal.mazdaeur.com/ --username <user> --password <pass>
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))

from comparator import PortalComparator


async def main():
    parser = argparse.ArgumentParser(description="Test parity between Old Portal (Baseline) and New Portal (Candidate).")
    parser.add_argument("--old", "--portal2", dest="old_portal", default="https://portal.mazdaeur.com/mme/", help="Old Portal URL (Baseline)")
    parser.add_argument("--new", "--portal1", dest="new_portal", default="https://mme.portal.mazdaeur.com/", help="New Portal URL (Candidate)")
    parser.add_argument("--username", required=True, help="Auth0/Portal username")
    parser.add_argument("--password", required=True, help="Auth0/Portal password")
    parser.add_argument("--headed", action="store_true", help="Run browser in visible mode")
    parser.add_argument("--output", default="regression_test_report.json", help="Output JSON report file")

    args = parser.parse_args()

    print("[+] Initializing Regression Parity Test:")
    print(f"    Old Portal (Baseline):  {args.old_portal}")
    print(f"    New Portal (Candidate): {args.new_portal}")

    comparator = PortalComparator(
        old_portal_url=args.old_portal,
        new_portal_url=args.new_portal,
        username=args.username,
        password=args.password,
        headless=not args.headed
    )

    print("[+] Logging in and evaluating parity...")
    report = await comparator.run_full_comparison()

    out_path = Path(args.output)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[✓] Full report saved to {out_path.resolve()}")

    s = report["summary"]
    print("\n" + "=" * 60)
    print("REGRESSION PARITY TEST SUMMARY:")
    print(f"  Parity Matches (Identical):        {s['identical_count']}")
    print(f"  Regressions (Missing in New):      {s['missing_count']}  <-- CRITICAL DEFECTS")
    print(f"  Mismatches (Different Target):     {s['mismatch_count']}")
    print(f"  Detailed Parity Differences:       {s['deep_parity_count']}")
    print(f"  New Additions (New in New Portal): {s['addition_count']}")
    print(f"  Runtime Errors Detected:           {s['error_count']}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
