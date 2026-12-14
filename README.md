# Mazda Portal Comparison Agent

An automated end-to-end regression testing and comparative analysis agent for Mazda Contao portals.

## Features
- **Automated Authentication**: Handles Auth0 SSO login on both portals automatically with your credentials.
- **Deep Feature Inspection**:
  - **Applications Catalog**: Compares all application cards, titles, descriptions, and target URLs.
  - **Navigation & Sitemaps**: Compares header navigation, dropdowns, and full sitemap routing.
  - **Document Handlers**: Detects whether portals use modern native responsive tables or legacy iframe `dialog.php` file managers.
  - **Console & Network Errors**: Intercepts JavaScript runtime exceptions, CORS policy blocks, and failed network requests (e.g. `net::ERR_FAILED`).
  - **Security Headers**: Verifies HSTS (`includeSubDomains`), X-Frame-Options, Content-Security-Policy, and Cache-Control.
  - **Footer & Legal Links**: Checks for missing links (Press, Mazda Europe, Logout) and text mismatches.
- **Side-by-Side Dashboard**:
  - Filterable by Identical, Mismatched, Missing, and Errors.
  - Export to JSON report or print to PDF.

---

## How to Run

### Method 1: Interactive Web Dashboard (Recommended)
Double-click `run.bat` or run:
```powershell
cd C:\Users\SH20476245\portal_comparison_agent
py -3.12 app.py
```
Then open your browser at **`http://127.0.0.1:8080`**, enter your username and password, and click **"Run Automated Comparison"**.

### Method 2: Command-Line Interface (CLI)
Run directly from PowerShell:
```powershell
py -3.12 C:\Users\SH20476245\portal_comparison_agent\cli.py --portal1 https://mme.portal.mazdaeur.com/ --portal2 https://portal.mazdaeur.com/mme/ --username "your_username" --password "your_password"
```
Output will be saved to `comparison_report.json`.
