# Mazda Portal Comparison Agent

An automated regression and parity testing agent for Mazda Contao portals. It logs in to the **Old** (baseline) and **New** (candidate) portal, crawls both, compares them element by element and returns a production-readiness verdict.

## Features
- **Foreground mode (default)**: two visible browser windows open, OLD (grey banner) and NEW (red banner). A banner on each page shows what the agent is doing right now. The dashboard shows a live progress bar and log, with a **Cancel** button.
- **Authentication**: Auth0 / Entra ID SSO with explicit wrong-password and MFA handling (in the visible browser you can complete an MFA prompt yourself).
- **Applications catalog**, navigation, tables (columns, sorting, row order), form fields, buttons, hover states, language consistency, documents, console/network errors.
- **Issues (start here)**: raw findings are grouped by root cause (same difference on every page / region = one issue) and then into ~10 themed groups, ranked by severity, with "likely regression / review / design change" labels. Mark an issue as **expected** once and it stays hidden in every later run (stored in `config/accepted_differences.json`, safe to commit and share). Export the list as CSV.
- **Screenshot viewer**: full-page screenshots of Old and New for every compared page, side by side with synchronised scrolling (or blended with an overlay slider). Elements reported as missing are outlined in red on the Old page, new elements in green on the New page. Files live in `runs/<run_id>/evidence/`.
- **Run history**: every run is saved under `runs/<run_id>/` and compared with the previous run of the same portal pair (new / resolved / unchanged defects).

## Run it

### macOS / Linux
```bash
./run.sh
```
`run.sh` creates `.venv`, installs the pinned dependencies, downloads Chromium for Playwright, and starts the dashboard. Open the URL it prints (default **http://127.0.0.1:8110**).

### Windows
Double-click `run.bat` (or `py -3.12 app.py`). Then run `py -3.12 -m playwright install chromium` once.

### Manual setup
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium   # required once, otherwise "Executable doesn't exist"
.venv/bin/python app.py
```

### Command line
```bash
export PORTAL_PASSWORD='...'            # or omit it and you will be prompted
python cli.py --username you@example.com                       # full run, visible browser
python cli.py --username you --mode QUICK --headless           # catalog only, hidden
python cli.py --username you --mode TARGETED --target-path user-manuals.html
```
The password is never accepted on the command line. A copy of the report is written to `--output` (default `regression_test_report.json`) and to `runs/<run_id>/report.json`.

## Testing modes
| Mode | What it does | Can yield READY? |
|---|---|---|
| FULL | Crawl, map, documents, catalog, deep parity | yes |
| QUICK | Login, catalog + filters, UI features, errors (no crawl) | no (partial scope) |
| INCREMENTAL | Re-tests only the pages that had defects in the previous run of this portal pair (falls back to FULL if there is none) | no |
| TARGETED | Only the pages you list (relative paths, one per line) | no |

Other settings (dashboard "Advanced settings" or CLI flags): max pages / crawl depth / deep-compared pages, expected languages, slow motion (ms) to watch more easily, reuse saved SSO sessions, ignore TLS errors (off by default, not recommended).

## How false positives are kept down
- **Stable pages**: every check waits for the network and DOM to settle instead of sleeping fixed times.
- **Retry to confirm**: any finding is re-run once after reloading both pages; findings that do not reproduce are dropped and listed as *suppressed* in the report (turn off with "Confirm findings" / `--no-confirm`).
- **Baseline-diffed errors**: console/network errors are collected on **both** portals; only errors new on the candidate count as regressions. Cancelled requests, third-party trackers and known noise are ignored (edit `config/ignore_rules.json`).
- **Mapping verification**: pages missing from the size-limited crawl are probed directly before being reported missing; low-confidence title matches are not deep-compared; pages already failing on the Old portal are not used as a baseline.
- **Catalog checks**: an application is reported missing only after a second load and a text search; slightly different wording is fuzzy-matched; if a catalog cannot be read the check is `NOT TESTED`, not "everything missing".
- **Dropdown menus**: every dropdown (hover or click) in the header/navigation is opened on both portals, its items are compared (matched by link target as well as wording), and screenshots of the *open* menus are shown in the screenshot viewer when they differ. Menus are found structurally, not by class name.
- **Link-target matching**: a button/link is matched by label, then by where it links to, then by icon, so translated or rebranded controls (Logout → Odjava, Twitter → X) and links that are no longer styled as buttons are not reported as missing.
- **Language**: the page's declared `<html lang>` is the authority; strings identical on the Old portal, product names and the signed-in user's name are never flagged.
- **Visible-text check**: an item reported missing is first looked for as plain text anywhere on the New page (any frame), so the same content rendered by different markup (iframe links vs table cells) is not a defect. Anchor links (`#skip`), the site root and form actions are never used to pair links.
- **Catalog order**: both portals are switched to the same alphabetical sort before the order is compared (Old defaults to a per-user "Mostly visited" order); if that is impossible the order is reported as NOT TESTED.
- **Normalisation**: comparisons ignore case, accents, punctuation, whitespace (and digits for dynamic text such as dates); catalog cards are not double-counted as generic links/headings; product names are never flagged as wrong-language text.
- **Login failures stop the run** instead of comparing two login pages.
- **Language**: short strings in languages closely related to the page's own (Croatian vs Slovenian/German...) are not flagged; short English UI strings are recognised as English.
- **Honest gate**: partial-scope runs and checks that could not execute can never produce *READY FOR PRODUCTION*.

## Portal configuration agent (SOP: Portal Configuration Migration and Parity)
Open **/config** (link in the dashboard header). It configures the NEW Contao by comparing it with the OLD Contao, following the SOP, and shows every step live in a visible browser (orange field highlight, OLD/NEW banner) plus a step table with before/after values and evidence screenshots.

| Mode | What it does |
|---|---|
| Inventory | Read-only. Lists the configured views (page tree, module list...) on both portals and diffs them. |
| Propose | Inventory + reads current values and builds the change plan (before/after). Saves nothing. |
| Apply to test | Applies the plan one change at a time **after your approval of each change** (or an explicit "approve all remaining"). Each change is saved, re-read and verified; a mismatch is restored and stops the run. |

The run is driven by a JSON **manifest** (SOP 15.2): market, environment (`acceptance` or `test` only), ticket, approver, old/new Contao backend URLs, and the changes. Each change edits one record by explicit `do`/`table`/`id` (ids are never guessed) and sets fields as literals, `{"from_source": "<old field>"}`, or `{"value": "...", "widget": "hidden"}` for picker widgets. `compare` fields are only compared with the old portal. "Load SOP starter manifest" gives a template whose ids are deliberately invalid until you fill them in. Missing or conflicting values block the run.

Guardrails: production is rejected; roles/groups/permissions, publication and access fields can never be written; deletion is not possible; role sync, image upload and translation import are **manual steps** the agent only lists; credentials are entered per run and never stored; before-state, after-state and rollbacks are appended to `config_runs/<run>/changelog.jsonl` (git-ignored) with screenshots (backend header masked).

Status: the manifest rules and the plan / approval / read-back / rollback logic are covered by unit tests (`tests/test_contao_config.py`, in-memory backend). The browser driver (`contao_config/driver.py`) follows standard Contao conventions (`?do=..&act=edit&id=..`, `ctrl_<field>`, `save`) but has **not yet been run against a real Contao backend**: do a Propose run first and check the plan against the real forms before any Apply run.

## Security notes
- The server binds to `127.0.0.1` only and rejects non-loopback `Host` headers.
- Portal URLs must be `https://` on `*.mazdaeur.com` (extend with `PORTAL_ALLOWED_HOSTS=example.com,...`).
- Credentials are kept in memory for the run, never written to reports. `runs/` and `.sessions/` (optional saved SSO cookies, mode 600) are git-ignored.

## Development
```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```
CI runs the same tests on every push (`.github/workflows/tests.yml`).
