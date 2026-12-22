"""
End-to-end check of the configuration agent against MOCK Contao backends (real Chromium + the real BackendDriver).

The mock follows the standard Contao conventions the driver relies on, so this validates the browser mechanics
(login, backend detection, listing, reading and writing fields incl. hidden pickers, saving, read-back, screenshots) -
it does NOT prove compatibility with your real Contao version.

Usage:  python tools/e2e_mock_contao.py <output-file> [PLAN|APPLY_AUTO]
"""

import asyncio
import datetime
import html
import ipaddress
import ssl
import sys
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from contao_config.sync import ConfigSync, SyncSettings  # noqa: E402

OPTIONS = {"type": ["regular", "root"], "language": ["en", "hu"], "inColumn": ["header", "main", "hero_section"]}


def make_cert(folder: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    (folder / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                                     serialization.NoEncryption()))
    return folder / "c.pem", folder / "k.pem"


def mock_state(new: bool):
    def pg(label, kind="regular", suffix=""):
        return (label, {"type": kind, "urlSuffix": suffix, "language": "en"})

    pages = {1: pg("MMUK", "root", "" if new else ".html"), 2: pg("Home"), 3: pg("Social media"), 4: pg("Facebook"), 5: pg("Instagram")}
    if not new:
        pages[6] = pg("Unsubscribe")
    if new:   # the new Contao uses different ids for the same pages
        pages = {k + 100: v for k, v in pages.items()}
        modules = {21: ("Header - Social Icons", {"pages": "", "orderPages": ""}),
                   22: ("Header - Utility Icons", {"pages": "102", "orderPages": "102"})}
        urgent = ["u1", "u2", "u3"]
    else:
        modules = {11: ("Header - Social Icons", {"pages": "5,4", "orderPages": "5,4"}),
                   12: ("Header - Utility Icons", {"pages": "2", "orderPages": "2"}),
                   13: ("Footer Column 1", {"pages": "2", "orderPages": "2"})}
        urgent = ["u1", "u2", "u3", "u4"]
    return {"pages": pages, "modules": modules, "articles": {31: ("Home article", {"inColumn": "header"})}, "urgent": urgent, "saves": 0}


def widget(name, value):
    if name in OPTIONS:
        opts = "".join(f'<option value="{o}"{" selected" if o == value else ""}>{o}</option>' for o in OPTIONS[name])
        return f'<select name="{name}" id="ctrl_{name}">{opts}</select>'
    if name in ("pages", "orderPages"):
        return f'<input type="hidden" name="{name}" id="ctrl_{name}" value="{html.escape(value)}">'
    return f'<input type="text" name="{name}" id="ctrl_{name}" value="{html.escape(value)}">'


def row(left, edit_href):
    return (f'<li class="tl_folder"><div class="tl_left">{left}</div><div class="tl_right">'
            f'<a href="{edit_href}" title="Edit record">edit</a></div></li>')


def make_handler(state):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, status=200, headers=None):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            return "sid=ok" in (self.headers.get("Cookie") or "")

        def _login(self, error=""):
            self._send('<html><body><form method="post" action=""><input name="username"><input type="password" name="password">'
                       f'<button type="submit">Login</button></form>{error}</body></html>')

        def _record(self, q):
            do, table, rid = q.get("do", [""])[0], q.get("table", [""])[0], int(q.get("id", ["0"])[0] or 0)
            if do == "page":
                return state["pages"].get(rid)
            if do == "themes" and table == "tl_module":
                return state["modules"].get(rid)
            if do == "article" and table == "tl_article":
                return state["articles"].get(rid)
            return None

        def _page(self, inner):
            self._send('<html><body class="be"><div id="tmenu"><a class="username">admin</a></div><div id="main">' + inner + "</div></body></html>")

        def do_GET(self):
            u = urlparse(self.path)
            if not u.path.startswith("/contao"):
                return self._send("not found", 404)
            if not self._authed():
                return self._login()
            q = parse_qs(u.query)
            do, table = q.get("do", [""])[0], q.get("table", [""])[0]
            if not do:
                return self._send('<html><body class="be"><div id="tmenu"><a class="username">admin</a></div><div id="left">'
                                  '<a href="/contao?do=page">Site structure</a><a href="/contao?do=themes">Themes</a>'
                                  '<a href="/contao?do=article">Articles</a><a href="/contao?do=urgent">Urgent messages</a></div>'
                                  '<div id="main">Welcome</div></body></html>')
            if q.get("act") == ["edit"]:
                rec = self._record(q)
                if not rec:
                    return self._send("no such record", 404)
                fields = "".join(f'<div class="widget"><label for="ctrl_{n}">{n}</label>{widget(n, v)}</div>' for n, v in rec[1].items())
                return self._page(f'<form class="tl_edit_form" id="tl_edit" method="post" action="">{fields}'
                                  '<button type="submit" name="save" id="save">Save</button></form>')
            if do == "page":
                rows = [row(f'<a href="/contao?do=article&amp;pn={i}">{html.escape(t)}</a> <span class="tl_gray">[{t.lower()}]</span>',
                            f"/contao?do=page&amp;act=edit&amp;id={i}") for i, (t, _) in state["pages"].items()]
            elif do == "themes" and not table:
                rows = [row("Default theme", "/contao?do=themes&amp;act=edit&amp;id=1")]
            elif do == "themes" and table == "tl_module":
                rows = [row(f'{html.escape(t)} <span class="tl_gray">(navigation)</span>',
                            f"/contao?do=themes&amp;table=tl_module&amp;act=edit&amp;id={i}") for i, (t, _) in state["modules"].items()]
            elif do == "article":
                rows = [row(html.escape(t), f"/contao?do=article&amp;table=tl_article&amp;act=edit&amp;id={i}") for i, (t, _) in state["articles"].items()]
            elif do == "urgent":
                rows = [row(msg, f"/contao?do=urgent&amp;act=edit&amp;id={n}") for n, msg in enumerate(state["urgent"], 1)]
            else:
                rows = []
            self._page("<ul>" + "".join(rows) + "</ul>")

        def do_POST(self):
            body = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode(), keep_blank_values=True)
            q = parse_qs(urlparse(self.path).query)
            if not self._authed():
                if body.get("username") == ["admin"] and body.get("password") == ["pw"]:
                    return self._send("", 303, {"Set-Cookie": "sid=ok; Path=/", "Location": "/contao"})
                return self._login("<p class='tl_error'>Login failed</p>")
            rec = self._record(q)
            if not rec or "save" not in body:
                return self._send("bad request", 400)
            for name in list(rec[1]):
                if name in body:
                    rec[1][name] = body[name][0]
            state["saves"] += 1
            self._send("", 303, {"Location": self.path})

    return H


def serve(state, certs):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*certs)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def main(out, mode):
    log = open(out, "w", encoding="utf-8")
    checks = []

    def check(name, ok, detail=""):
        checks.append(ok)
        log.write(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}\n")
        log.flush()

    tmp = Path(tempfile.mkdtemp(prefix="e2e_contao_"))
    certs = make_cert(tmp)
    old_state, new_state = mock_state(False), mock_state(True)
    old_srv, new_srv = serve(old_state, certs), serve(new_state, certs)
    old_url, new_url = (f"https://127.0.0.1:{s.server_address[1]}/" for s in (old_srv, new_srv))
    log.write(f"mode={mode} old={old_url} new={new_url}\n")
    sync = ConfigSync(old_url, new_url, "admin", "pw", settings=SyncSettings(mode=mode, headless=True, slow_mo_ms=0, ignore_tls_errors=True),
                      runs_dir=tmp / "runs", run_id="cfg-e2e")
    report = await sync.run()
    items = {i["id"]: i for i in report["items"]}
    for i in report["items"]:
        log.write(f"  [{i['sop']}] {i['status']:<11} {i['title']} :: {i['message'][:110]}\n")
    log.write(f"verdict: {report['verdict']}\n")

    check("backend auto-detected on both portals", report["old_backend_url"].endswith("/contao") and report["new_backend_url"].endswith("/contao"))
    check("page tree: Unsubscribe reported missing", "Unsubscribe" in items["page-tree"]["details"]["missing_in_new"])
    check("data collections: 4 vs 3 reported", any(r["old"] == 4 and r["new"] == 3 for r in items["data-collections"]["details"]["rows"]))
    check("old portal never written", old_state["saves"] == 0, f"saves={old_state['saves']}")
    check("utility icons already correct (ids mapped by title)", items["utility-icons"]["status"] == "ALREADY_OK")
    check("footer column 1 missing -> review", items["footer-col-1"]["status"] == "REVIEW")
    ev_dir = tmp / "runs" / "cfg-e2e" / "evidence"
    evid = [p.name for p in ev_dir.glob("*.jpg")] if ev_dir.exists() else []
    check("screenshots captured", len(evid) >= 4 and all((ev_dir / n).stat().st_size > 500 for n in evid), str(sorted(evid)[:8]))
    if mode == "PLAN":
        check("plan saves nothing", new_state["saves"] == 0)
        check("3 changes planned", report["tiles"]["planned"] == 3, str(report["tiles"]))
    else:
        check("root urlSuffix applied", new_state["pages"][101][1]["urlSuffix"] == ".html", new_state["pages"][101][1]["urlSuffix"])
        check("social pages copied by title, old order", new_state["modules"][21][1]["pages"] == "105,104", new_state["modules"][21][1]["pages"])
        check("orderPages copied", new_state["modules"][21][1]["orderPages"] == "105,104")
        check("hero section applied", new_state["articles"][31][1]["inColumn"] == "hero_section")
        check("3 applied, 0 problems", report["tiles"]["applied"] == 3 and report["tiles"]["problems"] == 0, str(report["tiles"]))
        check("after-screenshots exist", "after" in items["social-icons"]["evidence"])
    log.write("RESULT " + ("ALL PASS" if all(checks) else "SOME FAILED") + "\n")
    log.close()


if __name__ == "__main__":
    out_file = sys.argv[1]
    try:
        asyncio.run(main(out_file, sys.argv[2] if len(sys.argv) > 2 else "APPLY_AUTO"))
    except Exception:
        Path(out_file).write_text("CRASH\n" + traceback.format_exc(), encoding="utf-8")
