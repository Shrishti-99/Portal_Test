# Mazda Portal Comparison Agent

An automated regression and parity testing agent for Mazda Contao portals. It logs in to the **Old** (baseline) and **New** (candidate) portal, crawls both, compares them element by element and returns a production-readiness verdict.

## Features
- **Foreground mode (default)**: two visible browser windows open, OLD (grey banner) and NEW (red banner). A banner on each page shows what the agent is doing right now. The dashboard shows a live progress bar and log, with a **Cancel** button.
- **Authentication**: Auth0 / Entra ID SSO with explicit wrong-password and MFA handling (in the visible browser you can complete an MFA prompt yourself).
- **Applications catalog**, navigation, tables (columns, sorting, row order), form fields, buttons, hover states, language consistency, documents, console/network errors.
- **Issues (start here)**: raw findings are grouped by root cause (same difference on every page / region = one issue) and then into themed groups: *likely regressions*, *to review*, and a collapsed *cosmetic & layout* section for small things (alignment, hover colours, wording). Export the list as CSV.
- **Mark as expected, precisely**: one click on **Expected** hides that exact difference in every later scan, in every country (for a list issue its items are covered too, so a shorter list later stays hidden and only a genuinely new item shows). **always expect this kind** hides every difference of that kind, including new ones and other wording in future scans and other countries (e.g. all "Hover colours differ"). For finer control use *expected only here* (one page) or the small *expected* link next to a single item of a list (e.g. one footer link out of six). A toast offers **Undo**, and the **Expected list** button shows and revokes everything (stored in `config/accepted_differences.json`, safe to commit and share). "Mark all in group" hides only the issues shown now and is a separate, explicitly confirmed button. Expected differences never appear in the issues, findings, defect register, readiness gate or any export.
- **Layout / position check**: pagination, view switchers (grid/list), the search box, the breadcrumb and the page title are compared by position (left / centre / right), e.g. "Pagination: right-aligned on Old, left-aligned on New". Reported as cosmetic differences.
- **Export for project manager** (button in the Issues tab, also `python -m reports.exporter <run_id> [zip|xlsx|csv|html]`): an **Excel issue tracker** with one row per issue and the Old-vs-New screenshot as a real, copyable picture in the row (an **Open full size** link jumps to the full-size picture on the *Screenshots* sheet; columns: ID, status, priority P1-P3, severity, type, category, what is different, old/new, affected pages, steps to reproduce, recommended fix, assignee, notes; Status and Priority have dropdowns). The **ZIP** also contains the same list as CSV (screenshot column links to the picture) and as a web page, plus a `screenshots/` folder of full-size JPEGs. The **web page** is one self-contained file (screenshots embedded, click to open full size, Copy image / Save image); it can also be opened in a new tab without downloading. Missing applications, URL mismatches, runtime errors and documents are included alongside the parity issues; differences marked expected are never included.
- **Screenshot viewer**: full-page screenshots of Old and New for every compared page, side by side with synchronised scrolling (or blended with an overlay slider). Every element a finding is about is outlined and numbered in red on the Old page (green for new elements on the New page). Elements are located by their position in the page, so unlabeled dropdowns, radio buttons, icon-only buttons and controls inside iframes are outlined too. **Click a number** (on the picture or in the legend) to open a zoomed Old-vs-New view of just that element.
- **View image on an issue** opens only that difference (use the arrows to step through the pages/elements it affects). **Copy image** puts the Old + New comparison on the clipboard as one picture (title, page URL and run id included) so it can be pasted straight into a tracker; **Download** saves it as a PNG. Files live in `runs/<run_id>/evidence/`.
- **Run history**: every run is saved under `runs/<run_id>/` and compared with the previous run of the same portal pair (new / resolved / unchanged defects). The **Recent scans** panel under the form lists the last 3 scans and reloads any of them (tabs, screenshots and exports) from the UI.

Step-by-step instructions for every feature: see [USER_GUIDE.md](USER_GUIDE.md).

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
Open **/config** (button in the dashboard header; **Fix in Contao** on the parity results opens it with the scan's portals filled in). Same form as parity testing: old portal URL, new portal URL, username, password (the portal SSO account). The Contao backends are opened at `https://xxxx.portal.mazdaeur.com/contao` (new) and `https://portal.mazdaeur.com/xxxx/contao` (old); both sit behind the Mazda SSO, so the agent signs in there first and then fills Contao's own form if one is shown (override the addresses under *Advanced*). A wrong password stops the run with the SSO's message; keep *Live* on to complete an MFA prompt. After sign-in the agent reads both configurations in SOP order, applies what is missing in the new portal and verifies it. Both browser windows are visible (OLD grey / NEW pink banner, the setting being read or changed is highlighted orange) and the page shows live progress, a step list and, when finished, KPI tiles, a filterable table, a detail view with old / new / before / after screenshots, and **Export** (HTML report with embedded screenshots, CSV, JSON).

| Mode | What it does |
|---|---|
| Check access only | Signs in to both backends through the SSO and proves they can be read (Contao version, page tree, account rights). Compares and saves nothing. Run it first on a new market. |
| Plan only (default) | Reads and compares, shows what would change, saves nothing. Produces a fingerprinted plan for review. |
| Apply automatically | Applies every unambiguous change of the **approved plan**; each is saved, re-read and verified, restored if the value does not match, and the run stops at the first failure. |
| Ask before each change | Same, but waits for *Approve / Skip* per change in the page (or *Approve all remaining*). |

### Controlled workflow (recommended order)
1. **Plan only** - review the result and the exported report.
2. **Second-person approval** - in the plan results a *different person* than the operator enters their name and approves; the plan (every change and question, with a fingerprint) is then locked. Plans older than 72 hours, made for other portals or sections, or edited afterwards cannot be used.
3. **Apply** - tick the environment and backup confirmations, select the approved plan and run. The apply does **exactly** what the plan contains: a change whose record or source changed since approval is not applied and is listed as "not in the approved plan". (You can untick *Require an approved plan*; the report then says no plan was required.)
4. **Automatic safeguards during the apply** - a full-form backup of each record is saved before it is written (downloadable *Backup* button), every change is verified by read-back, and an optional read-only **verification pass** re-compares afterwards (every applied change must now compare identical) followed by a **public-side check** (old vs new home page: social links, footer links, sampled internal links load, `.html` suffix, no `.html.html`).
5. **Revert** - the **Revert Contao changes** card lists the latest apply runs and works at any time (also after a reload). *Review & revert* shows every change as *current value -> restored value*; you can revert everything or only the changes you pick, **preview** it first (nothing is saved), and come back later for the rest. Only values the run itself wrote are restored, and only on records nobody edited since (those are left alone, stay available, and are reported). Each restore is verified by read-back; nothing is deleted; reverted changes are remembered per run so nothing is restored twice.

### Account rights
Use a **dedicated Contao account** for the agent. The agent checks the signed-in account's backend navigation: if it sees administrator modules (users, groups, settings, maintenance, system log, template editor...) the report flags it and **applying is blocked** unless you tick *Allow a privileged account* (plan-only runs only warn). Suggested Contao user group for the agent account: modules *Site structure*, *Articles*, *Themes* (frontend modules, page layouts) and, if used, *News*; no *Users*, *Groups*, *System settings*, *Maintenance*, *Log*; page/article permissions to edit but not delete; only the fields you want the agent to touch under *Allowed excluded fields*. Check the exact permission names with your Contao administrator, as they differ between Contao versions.

### SOP parameters (open questions) and remembered decisions
- **SOP parameters** (`config/sop_parameters.json`, edit in the page under *SOP parameters*): hero CSS class, approved social pages per market (in order), translation package, role-sync script and approver. Each is an *open question* with the owner to ask until confirmed; unresolved ones are listed in every report ("Open questions" item). A confirmed value appears in the matching manual step, and **approved social pages replace copying the old module** (so the social icons follow the approved inventory, not legacy).
- **Remembered decisions** (`config/decisions.json`): when you answer an approval or new-field question you can remember the answer for this market or all markets; later runs reuse it without asking (visible in the report as "stored decision by ..."). A remembered value that no longer fits the form is ignored and the question is asked again. Manage them in the same panel, or switch off with *Reuse remembered decisions*.

Both files are committed with the repository so decisions are versioned alongside the SOP.

What is **applied** (only when the record is found unambiguously): root page URL suffix `.html` (SOP 4.1); the page lists and order of the Header social icons, Header utility icons and Footer columns 1-4 modules, copied from the old portal (old page ids are mapped to new ids by page title, SOP 5, 8) or taken from the approved social pages; the homepage article's display section `header` -> `hero_section` when exactly one article is still in `header` (SOP 6.1); plus the field-by-field changes below.
What is only **compared and reported** (needs a human): missing pages, modules and other records, record counts of other backend collections (urgent messages, external applications...), root language, protected and not-copyable fields, missing form sections/buttons, and every item the SOP marks as manual (hero asset/CSS class, news modules and reader, applications, urgent-message cleanup, translations, role sync). Zero or several matching candidates is always a review item, never a guess.

Guardrails: the operator must tick that the new portal may be configured and that a backup exists; roles/groups/permissions, publication and access fields can never be written; deletion is impossible; credentials are used for the run only and never stored; every change's before/after state and any rollback is appended to `config_runs/<run>/changelog.jsonl` (git-ignored) with screenshots (backend header masked) and a full-form backup in `config_runs/<run>/backup/`.

### Field-by-field comparison of every section
For each section you tick (Pages, Frontend modules, Articles, Page layouts, News archives) the agent pairs old and new records by name (only when the name is unique on both sides), opens both edit forms and compares **every control**, plus the form sections (legends) and buttons. Each field is classified:

| Class | Meaning | What happens |
|---|---|---|
| Similar | exists on both forms (same name), value differs, safe to copy | **applied automatically** (old value -> new) |
| Sensitive / renamed | alias, language, jump-to page, redirect, URL, templates; or a field that was renamed (found by its label) | **you are asked**; you see current vs proposed per record |
| New field | exists only on the new Contao form and is still empty | **you are asked for a value** (dropdown for selects); it is applied to every record that has the field. A field that already has a value is not asked again. |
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

Status: logic is covered by unit and integration tests (`tests/test_sections.py`, `tests/test_config_sections_sync.py`, `tests/test_config_controls.py`, `tests/test_plan_decisions_parameters.py`, `tests/test_config_api.py`, `tests/test_config_sync.py`, `tests/test_contao_config.py`; in-memory backend, the API tests need the HTTP client so run them outside restricted sandboxes). `tools/e2e_mock_contao.py [PLAN|APPLY_AUTO] [expire]`, `tools/e2e_mock_workflow.py` (plan -> approval -> apply -> backup -> verification -> public check -> undo) and `tools/e2e_ui_mock.py` (the same workflow through the page) drive the real driver, Chromium and the page against **mock** Contao backends over HTTPS. The mock follows the standard Contao conventions the driver relies on (`?do=..&act=edit&id=..`, `ctrl_<field>`, `save`, hidden page pickers, labels, fieldset legends, a public portal); it has **not been run against your real Contao versions**, so do a *Plan only* run first and compare the plan with the real forms before any apply run.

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
