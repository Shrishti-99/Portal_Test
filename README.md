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
Open **/config** (button in the dashboard header). Same form as parity testing: old portal URL, new portal URL, username, password. After sign-in the agent finds both Contao backends (`/contao`, or set them under *Advanced*), reads both configurations in SOP order, applies what is missing in the new portal and verifies it. Both browser windows are visible (OLD grey / NEW pink banner, the setting being read or changed is highlighted orange) and the page shows live progress, a step list and, when finished, KPI tiles, a filterable table, a detail view with old / new / before / after screenshots, and **Export** (HTML report with embedded screenshots, CSV, JSON).

| Mode | What it does |
|---|---|
| Apply automatically (default) | Applies every unambiguous change; each is saved, re-read and verified, restored if the value does not match, and the run stops at the first failure. |
| Ask before each change | Same, but waits for *Approve / Skip* per change in the page (or *Approve all remaining*). |
| Plan only | Reads and compares, shows what would change, saves nothing. |

What is **applied** (only when the record is found unambiguously): root page URL suffix `.html` (SOP 4.1); the page lists and order of the Header social icons, Header utility icons and Footer columns 1-4 modules, copied from the old portal (old page ids are mapped to new ids by page title, SOP 5, 8); the homepage article's display section `header` -> `hero_section` when exactly one article is still in `header` (SOP 6.1).
What is only **compared and reported** (needs a human): missing pages, modules and other records, record counts of other backend collections (urgent messages, external applications...), root language, protected and not-copyable fields, missing form sections/buttons, and every item the SOP marks as manual (hero asset/CSS class, news modules and reader, applications, urgent-message cleanup, translations, role sync). Zero or several matching candidates is always a review item, never a guess.

Guardrails: the operator must tick that the new portal may be configured; roles/groups/permissions, publication and access fields can never be written; deletion is impossible; credentials are used for the run only and never stored; every change's before/after state and any rollback is appended to `config_runs/<run>/changelog.jsonl` (git-ignored) with screenshots (backend header masked).

### Field-by-field comparison of every section
For each section you tick (Pages, Frontend modules, Articles, Page layouts, News archives) the agent pairs old and new records by name (only when the name is unique on both sides), opens both edit forms and compares **every control**, plus the form sections (legends) and buttons. Each field is classified:

| Class | Meaning | What happens |
|---|---|---|
| Similar | exists on both forms (same name), value differs, safe to copy | **applied automatically** (old value -> new) |
| Sensitive / renamed | alias, language, jump-to page, redirect, URL, templates; or a field that was renamed (found by its label) | **you are asked**; you see current vs proposed per record |
| New field | exists only on the new Contao form | **you are asked for a value** (dropdown for selects); it is applied to every record that has the field |
| Protected | published/start/stop, access groups, users, `type`, `dns`, ids, timestamps | never copied; listed |
| Not copyable | unmapped page reference, option missing in the new form, multi-value or file pickers, read-only | never copied; listed with the reason |

Select values are compared by their visible label (option ids differ between installations) and page references (jump-to, page lists) are mapped from old to new ids by page title; a reference that does not map to exactly one new page is never copied. Old-only fields, missing sections and missing buttons are reported. Questions appear in the live panel (even in *Apply automatically*); in *Plan only* they are listed as proposals and nothing is asked or saved.

### Reliability features
- **Plan, then verify:** every change is planned from freshly read values, saved, re-read and compared; a mismatch is restored and stops the run.
- **Stale-record guard:** if a record changed after the plan was made (a colleague edited it), nothing is written to it and nothing is "restored" over their edit.
- **Side-effect check:** the whole form is snapshotted before and after saving; fields Contao itself changed are flagged on the step.
- **Blast-radius limits:** max records compared per section and max automatic changes per run (excess becomes review items; run again to continue).
- **Transient-failure handling:** page loads are retried; if the Contao session expires mid-run the agent signs in again once and continues.
- **Isolation:** one unreadable area becomes a BLOCKED item and never aborts the others; Contao versions of both backends are read and shown.
- **Evidence and audit:** before/after screenshots, `changelog.jsonl` with immutable before-state, HTML/CSV/JSON export.

Status: logic is covered by unit tests (`tests/test_sections.py`, `tests/test_config_sections_sync.py`, `tests/test_config_sync.py`, `tests/test_contao_config.py`, in-memory backend). `tools/e2e_mock_contao.py [PLAN|APPLY_AUTO] [expire]` and `tools/e2e_ui_mock.py` drive the real driver, Chromium and the page against **mock** Contao backends over HTTPS (run them outside restricted sandboxes). The mock follows the standard Contao conventions the driver relies on (`?do=..&act=edit&id=..`, `ctrl_<field>`, `save`, hidden page pickers, labels, fieldset legends); it has **not been run against your real Contao versions**, so do a *Plan only* run first and compare the plan with the real forms before any apply run.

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
