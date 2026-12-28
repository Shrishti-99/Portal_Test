# Portal Validation & Configuration Agent: User Guide

A step-by-step guide for running the agent on your own computer. It has two tools in one web page:

| Tool | Address | What it does |
|---|---|---|
| **Parity testing** | `http://127.0.0.1:8110/` | Compares the **old** portal (`https://portal.mazdaeur.com/xxx/`) with the **new** portal (`https://xxx.portal.mazdaeur.com/`) and lists what is missing, different or broken. It only reads; it never changes either portal. |
| **Portal Configuration** | `http://127.0.0.1:8110/config` | Reads the old and new **Contao backends** and applies the missing configuration to the new portal (SOP *Portal Configuration Migration and Parity*). It **writes** to the new portal, so it has extra safeguards (Part 3). |

> The agent runs only on your machine (`127.0.0.1`). Nobody else can open your copy. Each teammate runs their own copy (see [Share it with a teammate](#6-share-it-with-a-teammate)). If port 8110 is busy, the agent picks the next free port and prints it.

---

## 1. One-time setup (Windows)

You need **Python 3.12** and **Git**.

1. **Get the code.**
   ```powershell
   git clone https://github.com/Shrishti-99/Portal_Test.git
   cd Portal_Test
   ```
   (If you already have the folder, run `git pull` to get the latest changes.)
2. **Create the environment and install packages.**
   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. **Install the browser the agent drives** (once):
   ```powershell
   .\.venv\Scripts\python.exe -m playwright install chromium
   ```
4. **Start the agent:**
   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```
   The console prints `Starting ... on http://127.0.0.1:8110`. Open that address in your browser. Leave the console window open while you work; closing it stops the agent.

After `git pull`, run step 2 again if `requirements.txt` changed, then restart the agent (Ctrl+C in the console, then step 4).

---

## 2. Parity testing (old portal vs new portal)

### 2.1 Start a scan
1. Open `http://127.0.0.1:8110/`.
2. Fill in the form:
   | Field | What to enter |
   |---|---|
   | **Old Portal URL** | `https://portal.mazdaeur.com/xxx/` (`xxx` = market code, e.g. `mmdk`) |
   | **New Portal URL** | `https://xxx.portal.mazdaeur.com/` (same market code) |
   | **User Name / Password** | Your portal / SSO login. They are used for this run only and are never stored. |
   | **Testing Mode** | `Full Migration Validation` (default), `Quick (catalog only)`, `Incremental Retest` (only pages that had defects last time), or `Targeted Scope` (pages you list, one per line). Only **Full** can give a READY verdict. |
   | **Watch live** | Ticked by default: two visible browser windows open so you can watch every step. Untick to run hidden. |
   | **Advanced settings** | Max pages, crawl depth, deep-compared pages, slow motion, expected languages, confirm findings, reuse saved SSO sessions, ignore TLS errors (leave off). |
3. Click **Execute Migration Validation Suite**.

### 2.2 While it runs
- Two Chromium windows open: **OLD** (grey banner) and **NEW** (red banner). The banner says what the agent is doing. **Do not click or close them.**
- If a login asks for **MFA**, complete it in that window; the agent waits.
- The page shows a progress bar and a live log. **Cancel run** stops the scan.
- A wrong password or a failed login stops the run instead of comparing two login pages.
- A full scan can take several minutes.

### 2.3 Read the results
1. **Production readiness gate** (top banner): `READY FOR PRODUCTION` or `NOT READY`, with the reasons and coverage notes.
2. **Tiles**: Parity Matches, Missing Items, Mismatched URLs, Runtime Errors, Detailed Parity. Click a tile to jump to that list.
3. **Tabs:**
   | Tab | Use it for |
   |---|---|
   | **Issues (start here)** | Raw findings grouped by root cause and ranked: *Likely regressions* (fix first), *To review*, *Cosmetic / layout*. |
   | Features & Applications | Every application/feature with its verdict and direct links for Old and New. |
   | All raw findings | The ungrouped element-level findings. Search and filter by area. |
   | Formal Defect Register | Auditable list with expected vs actual and the recommended fix. |
   | Page-by-Page Mapping Matrix | Which old page maps to which new page, or is missing. |
   | Errors in New Portal | Runtime errors and broken links that are **new** on the new portal. |
   | Buttons & Look & Feel / Functional Interactions | UI and interaction checks. |
4. **Look at a difference:** on an issue click **View image** to open a zoomed Old-vs-New picture of just that element (arrows step through pages). **Copy image** puts the picture on the clipboard (paste it into a bug tracker); **Download** saves a PNG.
5. **Compare screenshots** opens full-page Old and New side by side with synced scrolling (or an overlay slider). Differing elements are outlined and numbered; click a number to zoom.

### 2.4 Mark a difference as expected
Use this for deliberate changes (for example a redesign) so they stop appearing.

- **Expected** on an issue: hides that exact difference on **all pages, all portals and all countries**, in this run and every later run. If it is a list issue (missing menu items, footer links, hidden elements...), each item of the list is covered too, so a later scan whose list is shorter (some items were fixed) stays hidden; only a genuinely new item shows up, and only that item.
- **always expect this kind** (link under the button) or **Always expect this kind** (group header): hides every difference of that kind, including **new ones in future scans and in other countries** where the wording is different (for example every "Hover colours differ", whatever the menu text). Use this for design decisions that apply everywhere.
- **Mark all N in group expected** hides only the N issues shown now; a new difference of the same kind would still appear later. It asks for confirmation.
- **expected only here** (page list) hides it on one page only. The small **expected** link next to one list item hides just that item.
- A toast offers **Undo** right after marking.
- Marked items **never appear** in the Issues, All raw findings, Defect Register, screenshot views, the readiness gate or any export (Excel, CSV, web page, ZIP) of this or any later scan. They are shown **only** in the **Expected list** button (top right of the Issues tab), where you can **Revoke** them (a whole-kind rule is listed as *Whole kind, every scan*).
- The list is stored in `config/accepted_differences.json`. Commit it to share the decisions with the team.

### 2.5 Export for the project manager
In the Issues tab click **Export for project manager**:

| Option | You get |
|---|---|
| **Issue tracker (Excel)** | One row per issue: ID, status, priority P1-P3, severity, type, category, what is different, old/new, affected pages, steps to reproduce, fix, assignee, notes. Each row holds the screenshot as a real picture (click it, Ctrl+C to copy). **Open full size** in the row jumps to the full-size picture on the **Screenshots** sheet. Status and Priority have dropdowns. |
| **Complete package (ZIP)** | The Excel file, the CSV, the web page and a `screenshots/` folder of full-size images (open, copy or attach them directly). |
| **Web page (download .html)** | One self-contained file with the screenshots inside. Click a picture to open it full size; **Copy image** and **Save image** buttons are provided. |
| **Web page (view in a new tab)** | Opens the same page in a browser tab without saving a file. |
| **CSV only** | The same rows without pictures. |

Differences marked as expected are never included. If your browser or company policy blocks `.html` downloads, use **view in a new tab** or the ZIP.

### 2.6 Recent scans (history)
Below the form, **Recent scans** lists your **last 3** scans (date, old and new portal, verdict, number of defects).
- Click **Load** to bring a saved scan back with all its tabs, screenshots and export options. A grey banner says *"Showing saved scan ... This is not a live run"*; **Close** hides it.
- You cannot load a saved scan while a live scan is running.
- Every scan is saved in `runs/<run_id>/` (older ones stay on disk). A new scan is also compared with the previous scan of the same portal pair (new / resolved / unchanged defects).

### 2.7 Command-line alternative
```powershell
$env:PORTAL_PASSWORD = '...'            # or leave it out and you will be prompted
.\.venv\Scripts\python.exe cli.py --username you@example.com
.\.venv\Scripts\python.exe cli.py --username you --mode QUICK --headless
.\.venv\Scripts\python.exe -m reports.exporter <run_id> xlsx      # export a saved run
```

---

## 3. Portal Configuration (Contao backends)

Open `http://127.0.0.1:8110/config`, or click **Portal Configuration** in the header of the main page.

### 3.1 Before you start
- **Contao addresses.** The agent opens the backends at the standard addresses, built from the two portal URLs you enter (the page shows them under the URL fields):
  | Portal | Contao backend |
  |---|---|
  | New: `https://xxxx.portal.mazdaeur.com/` | `https://xxxx.portal.mazdaeur.com/contao` |
  | Old: `https://portal.mazdaeur.com/xxxx/` | `https://portal.mazdaeur.com/xxxx/contao` |

  (`xxxx` is the country/market code, e.g. `mmdk`.) The site root `https://portal.mazdaeur.com/contao` is a different Contao and is never used. Only if a market uses a different address, type it under *Advanced settings* (Old/New Contao backend URL).
- **Sign-in.** Use your **portal SSO username and password**. Both Contao backends sit behind the Mazda SSO: the agent signs in there, and then also fills Contao's own login form if one appears. A wrong password stops the run with the SSO's message. Keep **Live** ticked so you can complete an MFA prompt in the browser window.
- Use a **dedicated Contao account** for the agent (not a full administrator). The agent checks the account's backend menu: if it sees administrator modules (users, groups, settings, maintenance, log, template editor), **applying is blocked** unless you tick *Allow a privileged account* in Advanced settings. Plan-only runs only warn.
- Apply only to an **acceptance / test** environment, and take a **database backup first**.
- Roles, groups, permissions, publication and access fields can never be written, and the agent cannot delete anything.

### 3.2 The recommended workflow
0. **Fix from the parity results (optional).** On the parity results page click **Fix in Contao**. The configuration page opens with the same old and new portal and your user name filled in (the password is never carried over) and a short reminder of the steps below.
1. **Check access only** (mode *Check access only*)
   - Enter the portal URLs, username and password, then click **Check access**. No confirmations are needed.
   - The agent signs in to both Contao backends through the SSO, reads the Contao version and the page tree, checks the account's rights, and stops. Nothing is compared, planned or saved.
   - You get `ACCESS OK` or the exact reason it failed (wrong password, backend address not found, the account cannot open the backend). Do this first whenever you start on a new market.
2. **Plan only** (default mode)
   - Click **Compare & Plan**. The agent finds both Contao backends at the addresses in 3.1 and signs in through the SSO.
   - It reads and compares in SOP order and **saves nothing**. Two windows open (OLD grey, NEW pink) and the setting being read is highlighted orange.
3. **Review** the results: KPI tiles, a filterable table, and a detail view with old/new/before/after screenshots. Use **Export** for an HTML report (screenshots embedded), CSV or JSON.
4. **Second-person approval**
   - A **different person** opens the plan-review card, types their name and clicks **Approve plan**.
   - The plan is then locked with a fingerprint. A plan older than 72 hours, or made for other portals or sections, cannot be used.
5. **Apply**
   - Choose the mode:
     - **Apply automatically**: applies the unambiguous changes in the approved plan.
     - **Ask before each change**: waits for *Approve / Skip* per change, or *Approve all remaining*.
   - Tick **the environment confirmation** and **the backup confirmation**, select the approved plan, and start.
   - Each change is saved, re-read and compared. If the value does not match it is restored and the run stops.
6. **Check the report.** After applying, an automatic read-only **verification pass** re-compares both backends, then a **public-side check** compares the public pages (social links, footer links, `.html` suffix, sampled internal links).
7. **Revert** (if needed): see 3.7. You can revert everything or only some changes, preview first, and come back later for the rest.

### 3.3 Sections compared field by field
Tick which sections to compare under *Advanced settings*: **Pages, Frontend modules, Articles, Page layouts, News archives**. Records are paired by name (only when the name is unique on both sides). Every field is classified:

| Class | What happens |
|---|---|
| **Similar field** (same name, different value, safe) | Applied automatically (old value copied to new). |
| **Sensitive or renamed** (alias, language, jump-to page, redirect, URL, templates) | You are **asked** and see the current and proposed value per record. |
| **New field** (only on the new form, still empty) | You are **asked for a value**; one answer is applied to every record that has the field. |
| **Protected** (publication, access groups, users, type, ids, timestamps) | Never copied; listed. |
| **Not copyable** (unmapped page, missing option, multi-value or file picker) | Never copied; listed with the reason. |

Questions appear in the live panel. Choose **Apply this value / Approve and apply** or **Skip**. Tick *remember* to reuse the answer in later runs.

### 3.4 What the SOP steps do
- Applied automatically (when the record is found unambiguously): root page URL suffix `.html`; header social icons, header utility icons and footer columns 1-4 (page lists and order mapped from old to new by page title); the homepage article section `header` to `hero_section`.
- Reported only (needs a person): missing pages and modules, news modules, applications, urgent-message cleanup, translations, role sync, hero CSS class. Zero or several matching records is always a review item, never a guess.

### 3.5 SOP parameters and remembered decisions
Expand **SOP parameters (open questions) & remembered decisions** on the page.
- **SOP parameters:** hero CSS class, approved social pages per market, translation package, role-sync script and approver. Unresolved ones are listed in every report until you fill them in.
- **Remembered decisions:** answers you chose to remember. Click **Forget** to remove one, or untick *Reuse remembered decisions* to ignore them.

### 3.6 Safeguards that run automatically
Stale-record guard (never overwrites a colleague's edit), side-effect check, retries and one automatic re-login, a limit on records per section (default 60) and changes per run (default 40), and one failing area never stops the others. Backups and the changelog are written to `config_runs/<run>/` (not committed to git).

### 3.7 Revert Contao changes
Every apply run can be reverted, now or later. Reverting only writes values the run itself wrote, and never deletes anything.

1. On the configuration page, open the **Revert Contao changes** card (under the form). It lists the latest runs that changed the new portal, with their date, market, number of verified changes and a status: *Can be reverted*, *Partly reverted (x of y)* or *Reverted*. (Right after a run, the **Revert this run** button in the results does the same.)
2. Click **Review & revert**. A window lists every change of that run with the **current value → the value it will be set back to**. Untick any change you want to keep.
3. Enter your portal username and password. Then either:
   - **Preview (saves nothing):** reads the current values and shows what would be restored and what would be left alone. Use this first if you are unsure.
   - **Revert selected:** tick the confirmation and click it. Each restore is saved, re-read and checked; a restore that does not verify is rolled back.
4. Read the result. A change whose record somebody else edited after the run is **left alone** (it would overwrite their edit) and stays available: fix the conflict and revert it later.
5. Reverted changes are remembered per run, so nothing is restored twice. After a partial revert use **Revert the remaining N** (results page) or the card again for the rest.

Tip: the **Backup** button on a run's results downloads a full copy of every record taken before the agent wrote to it, as an extra restore point.

---

## 4. Where things are stored

| Path | Contents |
|---|---|
| `runs/<run_id>/` | Each parity scan: `report.json`, `meta.json`, screenshots in `evidence/` |
| `config/accepted_differences.json` | Differences marked as expected (shared, safe to commit) |
| `config/ignore_rules.json` | Noise ignored in the error checks |
| `config/decisions.json`, `config/sop_parameters.json` | Configuration agent decisions and SOP answers |
| `config_runs/<run>/` | Configuration runs: plan, changelog, backups, screenshots (not committed) |

---

## 5. Troubleshooting

| Problem | What to do |
|---|---|
| `Executable doesn't exist` when starting a scan | Run the Chromium install again (setup step 3). |
| Page does not open | Use the exact address the console printed; the port can be 8111 or higher if 8110 was busy. |
| Old agent still running after a restart | Stop the old console window (Ctrl+C) before starting a new one. |
| Login fails or the run stops at sign-in | Check the username and password, and finish any MFA prompt in the visible window. |
| `.html` export will not download | Use **Web page (view in a new tab)** or the ZIP. Some company browsers block `.html` downloads. |
| Excel pictures look small | Click **Open full size** in the row, or use the files in the ZIP's `screenshots/` folder. |
| A difference keeps coming back | It was not marked as expected, or it was revoked. Check the **Expected list**. |
| Configuration run says "privileged account" | Use a dedicated limited Contao account (3.1), or tick *Allow a privileged account* knowingly. |
| Configuration run stops: "Sign-in ... failed: SSO authentication error" | The SSO rejected the user name or password. Use the same credentials as the portal login, then run **Check access only** again. |
| "Contao backend not found" or "no Contao backend opened" | Check the two addresses shown under the URL fields. If the market uses another address, type it under *Advanced settings* (Old/New Contao backend URL). Also confirm the account is allowed to open the Contao backend. |
| The SSO asks for MFA during a configuration run | Keep **Live** ticked and complete the prompt in the browser window; with Live off the run cannot wait for you. |
| Apply is blocked: "no approved plan" | Run **Plan only**, have a second person approve it, then select it in the apply step. |
| A scan is slow | Lower *Max pages* and *Deep-compared pages* in Advanced settings, or use **Quick** / **Targeted** mode. |

---

## 6. Share it with a teammate

1. On GitHub, open the repository **Settings -> Collaborators** and add the person.
2. They clone the repository and follow [One-time setup](#1-one-time-setup-windows) on their own computer.
3. They run their own scans with their own credentials.
4. To share expected-difference decisions or SOP answers, commit `config/accepted_differences.json`, `config/decisions.json` and `config/sop_parameters.json` and have them `git pull`.

Do not expose the agent on the network: it accepts credentials and, in Configuration mode, can write to the new portal.
