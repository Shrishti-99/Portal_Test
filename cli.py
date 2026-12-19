"""
CLI Runner for Mazda Portal Regression Testing Agent
Usage:
    python cli.py --old https://portal.mazdaeur.com/mme/ --new https://mme.portal.mazdaeur.com/ --username <user>
The password is read from the PORTAL_PASSWORD environment variable or prompted for (never passed on the command line).
The browser is visible by default; pass --headless to hide it.
"""

import argparse
import asyncio
import getpass
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))

from comparator import PortalComparator
from core.config import RunSettings, TEST_MODES
from core.progress import ProgressReporter
from core.security import validate_portal_url


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Test parity between Old Portal (Baseline) and New Portal (Candidate).")
    parser.add_argument("--old", "--portal2", dest="old_portal", default="https://portal.mazdaeur.com/mme/", help="Old Portal URL (Baseline)")
    parser.add_argument("--new", "--portal1", dest="new_portal", default="https://mme.portal.mazdaeur.com/", help="New Portal URL (Candidate)")
    parser.add_argument("--username", default=os.environ.get("PORTAL_USERNAME"), help="Portal / SSO username (or PORTAL_USERNAME)")
    parser.add_argument("--mode", choices=TEST_MODES, default="FULL", help="FULL, QUICK (catalog only), INCREMENTAL (re-test last run's defects), TARGETED (--target-path)")
    parser.add_argument("--target-path", action="append", default=[], help="Page path for TARGETED mode, e.g. user-manuals.html (repeatable)")
    parser.add_argument("--language", action="append", default=[], help="Expected page language code, e.g. hu (repeatable)")
    parser.add_argument("--headless", action="store_true", help="Run the browser hidden (default: visible foreground browser)")
    parser.add_argument("--slow-mo", type=int, default=0, help="Milliseconds to slow every browser action so you can follow it")
    parser.add_argument("--max-pages", type=int, default=40, help="Crawl page limit per portal")
    parser.add_argument("--max-depth", type=int, default=3, help="Crawl depth")
    parser.add_argument("--max-deep-pages", type=int, default=30, help="Page pairs compared in depth")
    parser.add_argument("--insecure", action="store_true", help="Ignore TLS certificate errors (not recommended)")
    parser.add_argument("--reuse-session", action="store_true", help="Reuse saved SSO sessions from .sessions/")
    parser.add_argument("--no-confirm", action="store_true", help="Do not re-run findings to confirm they reproduce")
    parser.add_argument("--output", default="regression_test_report.json", help="Also write the JSON report to this file")
    return parser


async def main():
    args = build_parser().parse_args()
    if not args.username:
        sys.exit("Username required: --username or PORTAL_USERNAME")
    password = os.environ.get("PORTAL_PASSWORD") or getpass.getpass("Portal password: ")
    try:
        old_url = validate_portal_url(args.old_portal, "Old Portal URL")
        new_url = validate_portal_url(args.new_portal, "New Portal URL")
        settings = RunSettings(
            test_mode=args.mode, headless=args.headless, slow_mo_ms=args.slow_mo, ignore_tls_errors=args.insecure,
            max_depth=args.max_depth, max_pages=args.max_pages, max_deep_pages=args.max_deep_pages,
            target_paths=args.target_path, languages=args.language, reuse_session=args.reuse_session,
            confirm_findings=not args.no_confirm)
    except ValueError as e:
        sys.exit(str(e))

    print("[+] Initializing Regression Parity Test:")
    print(f"    Old Portal (Baseline):  {old_url}")
    print(f"    New Portal (Candidate): {new_url}")

    comparator = PortalComparator(old_url, new_url, args.username, password, settings=settings,
                                  reporter=ProgressReporter(echo=True))
    report = await comparator.run_full_comparison()

    out_path = Path(args.output)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[✓] Full report saved to {out_path.resolve()} (also runs/{report['run_id']}/report.json)")

    s = report["summary"]
    print("\n" + "=" * 60)
    print("REGRESSION PARITY TEST SUMMARY:")
    print(f"  Verdict:                           {report['executive_summary']['production_readiness']}")
    print(f"  Parity Matches (Identical):        {s['identical_count']}")
    print(f"  Regressions (Missing in New):      {s['missing_count']}  <-- CRITICAL DEFECTS")
    print(f"  Mismatches (Different Target):     {s['mismatch_count']}")
    print(f"  Detailed Parity Differences:       {s['deep_parity_count']}")
    print(f"  New Additions (New in New Portal): {s['addition_count']}")
    print(f"  New Runtime Errors (vs baseline):  {s['error_count']}")
    print(f"  Flaky findings suppressed:         {s['suppressed_unstable_count']}")
    diff = report.get("run_diff")
    if diff:
        print(f"  Since run {diff['previous_run_id']}: {len(diff['new'])} new, {len(diff['resolved'])} resolved, {diff['persistent_count']} unchanged")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
