"""
End-to-end check of the configuration agent against MOCK Contao backends (real Chromium + the real BackendDriver).

The mock follows the standard Contao conventions the driver relies on, so this validates the browser mechanics
(login, backend detection, listing, reading and writing fields incl. hidden pickers, saving, read-back, screenshots,
questions, session re-login) - it does NOT prove compatibility with your real Contao version.

Usage:  python tools/e2e_mock_contao.py <output-file> [PLAN|APPLY_AUTO] [expire]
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
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from contao_config.sync import ConfigSync, SyncSettings  # noqa: E402

OPTIONS = {"type": ["regular", "root"], "language": ["en", "hu"], "inColumn": ["header", "main", "hero_section"], "searchable": ["", "yes", "no"]}
LABELS = {"type": "Page type", "language": "Language", "description": "Description", "alias": "Alias", "published": "Published",
          "urlSuffix": "URL suffix", "searchable": "Searchable", "inColumn": "Layout section", "pages": "Pages"}
CHECKBOXES = {"published"}
LEGEND_OF = {"searchable": "Meta"}


def make_cert(folder: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    (folder / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                                     serialization.NoEncryption()))
    return folder / "c.pem", folder / "k.pem"


def mock_state(new: bool, expire_at: int = 0, sso: str = "", prefix: str = ""):
    """sso: '' = Contao's own login form only; 'direct' = the SSO sign-in grants the backend; 'form' = SSO first, then Contao's form."""
    def pg(label, kind="regular", suffix="", desc="", alias=None):
        fields = {"type": kind, "urlSuffix": suffix, "language": "en", "description": desc,
                  "alias": label.lower().replace(" ", "-") if alias is None else alias, "published": "" if new else "1"}
        if new:
            fields["searchable"] = ""          # a field that exists only in the new Contao
        return (label, fields)

    pages = {1: pg("MMUK", "root", "" if new else ".html"),
             2: pg("Home", desc="" if new else "Welcome to MMUK", alias="start" if new else "home"),
             3: pg("Social media"), 4: pg("Facebook"), 5: pg("Instagram")}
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
    return {"pages": pages, "modules": modules, "articles": {31: ("Home article", {"inColumn": "header"})}, "urgent": urgent,
            "saves": 0, "gets": 0, "expire_at": expire_at, "valid": True, "expired": 0, "new": new,
            "sso": sso, "prefix": prefix, "sso_url": "", "sso_valid": True, "sso_redirects": 0, "form_logins": 0}


def widget(name, value):
    if name in OPTIONS:
        opts = "".join(f'<option value="{o}"{" selected" if o == value else ""}>{o or "-"}</option>' for o in OPTIONS[name])
        return f'<select name="{name}" id="ctrl_{name}">{opts}</select>'
    if name in ("pages", "orderPages"):
        return f'<input type="hidden" name="{name}" id="ctrl_{name}" value="{html.escape(value)}">'
    if name in CHECKBOXES:
        return f'<input type="checkbox" name="{name}" id="ctrl_{name}" value="1"{" checked" if value else ""}>'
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
            return "sid=ok" in (self.headers.get("Cookie") or "") and state["valid"]

        def _sso_session(self):
            return "sso=ok" in (self.headers.get("Cookie") or "") and state["sso_valid"]

        def _path(self, raw):
            p = state["prefix"]
            return raw[len(p):] or "/" if p and raw.startswith(p) else raw

        def _login(self, error=""):
            self._send('<html><body><form method="post" action=""><input name="username"><input type="password" name="password">'
                       f'<button type="submit">Login</button></form>{error}</body></html>')

        def _need_login(self):
            """Not signed in to the backend: the SSO sign-in first (when the backend sits behind it), else Contao's own form."""
            if state["sso"] and not self._sso_session():
                state["sso_redirects"] += 1
                back = f"https://{self.headers.get('Host')}{self.path}"
                return self._send("", 302, {"Location": f"{state['sso_url']}/login?return={quote(back, safe='')}"})
            return self._login()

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

        def _public(self):
            """The visitor-facing portal: header social links follow the social module's page list, links follow the root URL suffix."""
            root = 101 if state["new"] else 1
            sfx = state["pages"][root][1]["urlSuffix"]
            social_ids = [i for i in (state["modules"][21 if state["new"] else 11][1]["pages"] or "").split(",") if i]
            social = "".join(f'<a href="https://www.{state["pages"][int(i)][0].lower()}.com/mazda">{state["pages"][int(i)][0]}</a>' for i in social_ids if int(i) in state["pages"])
            self._send(f'<html><head><title>Portal</title></head><body><header>{social}</header><nav><a href="/home{sfx}">Home</a> '
                       f'<a href="/contact{sfx}">Contact</a></nav><main>Welcome</main>'
                       '<footer><a href="/privacy.html">Data Protection</a> <a href="/press.html">Press</a></footer></body></html>')

        def do_GET(self):
            u = urlparse(self.path)
            path = self._path(u.path)
            if path == "/sso-callback":      # the portal's SSO callback: the SSO sign-in succeeded
                state["valid"] = state["sso_valid"] = True
                cookies = ["sso=ok; Path=/"] + (["sid=ok; Path=/"] if state["sso"] == "direct" else [])
                self.send_response(302)
                for c in cookies:
                    self.send_header("Set-Cookie", c)
                self.send_header("Location", state["prefix"] + parse_qs(u.query).get("to", ["/contao"])[0])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not path.startswith("/contao"):
                return self._public()
            if not self._authed():
                return self._need_login()
            state["gets"] += 1
            if state["expire_at"] and state["gets"] == state["expire_at"]:      # one-time server-side session expiry
                state["valid"], state["sso_valid"], state["expired"] = False, False, state["expired"] + 1
                return self._need_login()
            q = parse_qs(u.query)
            do, table = q.get("do", [""])[0], q.get("table", [""])[0]
            if not do:
                return self._send('<html><body class="be"><div id="tmenu"><a class="username">admin</a></div><div id="left">'
                                  '<a href="/contao?do=page">Site structure</a><a href="/contao?do=themes">Themes</a>'
                                  '<a href="/contao?do=article">Articles</a><a href="/contao?do=urgent">Urgent messages</a></div>'
                                  '<div id="main">Welcome</div><div id="footer">Contao Open Source CMS ' + ('5.3.1' if state["new"] else '3.5.30') + '</div></body></html>')
            if q.get("act") == ["edit"]:
                rec = self._record(q)
                if not rec:
                    return self._send("no such record", 404)
                main = "".join(f'<div class="widget"><h3><label for="ctrl_{n}">{LABELS.get(n, n)}</label></h3>{widget(n, v)}</div>'
                               for n, v in rec[1].items() if n not in LEGEND_OF)
                meta = "".join(f'<div class="widget"><h3><label for="ctrl_{n}">{LABELS.get(n, n)}</label></h3>{widget(n, v)}</div>'
                               for n, v in rec[1].items() if n in LEGEND_OF)
                legends = '<fieldset class="tl_box"><legend>Title and type</legend>' + main + "</fieldset>"
                if meta:
                    legends += '<fieldset class="tl_box"><legend>Meta</legend>' + meta + "</fieldset>"
                if not state["new"]:
                    legends += '<fieldset class="tl_box"><legend>Expert settings</legend></fieldset>'
                buttons = '<div class="tl_submit_container"><button type="submit" name="save" id="save">Save</button>' + \
                          ('' if state["new"] else '<button type="submit" name="saveNclose">Save and close</button>') + "</div>"
                return self._page(f'<form class="tl_edit_form" id="tl_edit" method="post" action="">{legends}{buttons}</form>')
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
                    state["valid"] = True
                    state["form_logins"] += 1
                    return self._send("", 303, {"Set-Cookie": "sid=ok; Path=/", "Location": state["prefix"] + "/contao"})
                return self._login("<p class='tl_error'>Login failed</p>")
            rec = self._record(q)
            if not rec or "save" not in body:
                return self._send("bad request", 400)
            for name in list(rec[1]):
                if name in body:
                    rec[1][name] = body[name][0]
                elif name in CHECKBOXES:
                    rec[1][name] = ""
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


def serve_sso(certs, prefixes):
    """A stand-in for the Mazda SSO: a separate host (localhost vs 127.0.0.1), username + password form, then back to the portal's callback.
    `prefixes` maps a portal origin to the path prefix of its callback (old portals live under /xxxx)."""
    seen = {"logins": 0, "failures": 0}

    class S(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _page(self, back, error=""):
            data = ('<html><head><title>Sign in</title></head><body><h1>Mazda SSO</h1>'
                    f'<form method="post" action="/login?return={quote(back, safe="")}">'
                    '<input type="text" name="username" autocomplete="username"><input type="password" name="password">'
                    f'<button type="submit">Log in</button></form>{error}</body></html>').encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._page(unquote(parse_qs(urlparse(self.path).query).get("return", [""])[0]))

        def do_POST(self):
            body = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode(), keep_blank_values=True)
            back = unquote(parse_qs(urlparse(self.path).query).get("return", [""])[0])
            if body.get("username") != ["admin"] or body.get("password") != ["pw"]:
                seen["failures"] += 1
                return self._page(back, '<div class="error">Wrong username or password</div>')
            seen["logins"] += 1
            target = urlparse(back)
            origin = f"{target.scheme}://{target.netloc}"
            prefix = prefixes.get(origin, "")
            self.send_response(302)
            self.send_header("Location", f"{origin}{prefix}/sso-callback?to=" + quote(target.path[len(prefix):] if prefix and target.path.startswith(prefix) else target.path, safe="/"))
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), S)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*certs)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.seen = seen
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def run_with_answers(sync, answers):
    """Runs the sync, answering each question as it appears."""
    task = asyncio.create_task(sync.run())
    seen = []
    while not task.done():
        q = sync.pending_question
        if q and q["id"] not in seen:
            seen.append(q["id"])
            decision, value = answers.get(q["id"], ("skip", None))
            err = sync.answer_question(q["id"], decision, value)
            assert err is None, err
        await asyncio.sleep(0.1)
    return seen, task.result()


async def sso_extras(certs, tmp, check, log):
    """'Check access only' and a wrong password against SSO-protected mock backends (old under /mmdk, SSO first then Contao's form on the new one)."""
    old_state, new_state = mock_state(False, sso="direct", prefix="/mmdk"), mock_state(True, sso="form")
    old_srv, new_srv = serve(old_state, certs), serve(new_state, certs)
    old_origin, new_origin = (f"https://127.0.0.1:{s.server_address[1]}" for s in (old_srv, new_srv))
    sso = serve_sso(certs, {old_origin: "/mmdk", new_origin: ""})
    for st in (old_state, new_state):
        st["sso_url"] = f"https://localhost:{sso.server_address[1]}"
    settings = SyncSettings(mode="CHECK", headless=True, slow_mo_ms=0, ignore_tls_errors=True)

    report = await ConfigSync(old_origin + "/mmdk/", new_origin + "/", "admin", "pw", settings=settings, runs_dir=tmp / "runs", run_id="cfg-check").run()
    items = {i["id"]: i for i in report["items"]}
    log.write(f"CHECK verdict: {report['verdict']}\n")
    for i in report["items"]:
        log.write(f"  {i['status']:<11} {i['title']} :: {i['message'][:140]}\n")
    check("CHECK: both backends reachable through the SSO", report["verdict"].startswith("ACCESS OK"), report["verdict"])
    check("CHECK: old backend is <portal>/xxxx/contao, new is <host>/contao",
          report["old_backend_url"] == old_origin + "/mmdk/contao" and report["new_backend_url"] == new_origin + "/contao",
          f"{report['old_backend_url']} | {report['new_backend_url']}")
    check("CHECK: read access proven on both", items["access-old"]["status"] == "ALREADY_OK" and items["access-new"]["status"] == "ALREADY_OK")
    check("CHECK: nothing was written", old_state["saves"] == 0 and new_state["saves"] == 0)
    check("CHECK: nothing was compared (no plan)", "plan" not in report and not any(i["id"] == "page-tree" for i in report["items"]))
    check("CHECK: SSO sign-in happened on both, Contao form only where the backend asks", old_state["sso_redirects"] >= 1 and new_state["sso_redirects"] >= 1
          and old_state["form_logins"] == 0 and new_state["form_logins"] >= 1, f"{old_state['sso_redirects']}/{new_state['sso_redirects']} forms {old_state['form_logins']}/{new_state['form_logins']}")

    bad_old, bad_new = mock_state(False, sso="direct", prefix="/mmdk"), mock_state(True, sso="direct")
    srv_a, srv_b = serve(bad_old, certs), serve(bad_new, certs)
    oa, ob = (f"https://127.0.0.1:{s.server_address[1]}" for s in (srv_a, srv_b))
    sso2 = serve_sso(certs, {oa: "/mmdk", ob: ""})
    for st in (bad_old, bad_new):
        st["sso_url"] = f"https://localhost:{sso2.server_address[1]}"
    wrong = await ConfigSync(oa + "/mmdk/", ob + "/", "admin", "wrong", settings=settings, runs_dir=tmp / "runs", run_id="cfg-bad").run()
    log.write(f"WRONG PASSWORD verdict: {wrong['verdict']}\n")
    check("wrong password: run stops with the SSO's message, nothing opened or written",
          wrong["verdict"].startswith("STOPPED") and "Wrong username or password" in wrong["verdict"] and bad_new["saves"] == 0 and sso2.seen["failures"] >= 1,
          wrong["verdict"][:200])


async def main(out, mode, expire, sso=False):
    log = open(out, "w", encoding="utf-8")
    checks = []

    def check(name, ok, detail=""):
        checks.append(ok)
        log.write(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}\n")
        log.flush()

    tmp = Path(tempfile.mkdtemp(prefix="e2e_contao_"))
    certs = make_cert(tmp)
    old_state = mock_state(False, sso="direct" if sso else "", prefix="/mmdk" if sso else "")
    new_state = mock_state(True, expire_at=25 if expire else 0, sso="form" if sso else "")
    old_srv, new_srv = serve(old_state, certs), serve(new_state, certs)
    old_origin, new_origin = (f"https://127.0.0.1:{s.server_address[1]}" for s in (old_srv, new_srv))
    if sso:
        sso_srv = serve_sso(certs, {old_origin: "/mmdk", new_origin: ""})
        for st in (old_state, new_state):
            st["sso_url"] = f"https://localhost:{sso_srv.server_address[1]}"
    old_url, new_url = old_origin + ("/mmdk/" if sso else "/"), new_origin + "/"
    log.write(f"mode={mode} expire={expire} sso={sso} old={old_url} new={new_url}\n")
    sync = ConfigSync(old_url, new_url, "admin", "pw", settings=SyncSettings(mode=mode, headless=True, slow_mo_ms=0, ignore_tls_errors=True),
                      runs_dir=tmp / "runs", run_id="cfg-e2e")
    seen, report = await run_with_answers(sync, {"q-pages-alias": ("apply", None), "q-pages-searchable-new": ("apply", "yes")})
    items = {i["id"]: i for i in report["items"]}
    for i in report["items"]:
        log.write(f"  [{i['sop']}] {i['status']:<11} {i['title']} :: {i['message'][:110]}\n")
    log.write(f"verdict: {report['verdict']}\n")

    check("backend auto-detected on both portals", report["old_backend_url"].endswith("/contao") and report["new_backend_url"].endswith("/contao"))
    check("Contao versions read from the footer", report["versions"] == {"old": "3.5.30", "new": "5.3.1"}, str(report["versions"]))
    check("page tree: Unsubscribe reported missing", "Unsubscribe" in items["page-tree"]["details"]["missing_in_new"])
    check("data collections: 4 vs 3 reported", any(r["old"] == 4 and r["new"] == 3 for r in items["data-collections"]["details"]["rows"]))
    check("old portal never written", old_state["saves"] == 0, f"saves={old_state['saves']}")
    check("utility icons already correct (ids mapped by title)", items["utility-icons"]["status"] == "ALREADY_OK")
    check("footer column 1 missing -> review", items["footer-col-1"]["status"] == "REVIEW")
    summary = items["pages-summary"]["details"]
    check("pages compared field by field", summary["totals"]["same"] > 10 and len(summary["records"]) == 5, str(summary["totals"]))
    check("protected 'Published' reported, never copied", any(r["field"] == "Published" for r in summary["protected"]))
    check("form section 'Expert settings' and button 'Save and close' reported missing",
          any("Expert settings" in r["legends_missing"] and "Save and close" in r["buttons_missing"] for r in summary["form_differences"]))
    ev_dir = tmp / "runs" / "cfg-e2e" / "evidence"
    evid = [p.name for p in ev_dir.glob("*.jpg")] if ev_dir.exists() else []
    check("screenshots captured", len(evid) >= 4 and all((ev_dir / n).stat().st_size > 500 for n in evid), str(sorted(evid)[:6]))
    home = new_state["pages"][102][1]
    if mode == "PLAN":
        check("plan saves nothing and asks nothing", new_state["saves"] == 0 and not seen, f"saves={new_state['saves']} asked={seen}")
        check("4 changes planned (3 SOP + Home description)", report["tiles"]["planned"] == 4, str(report["tiles"]))
        check("questions listed as proposals", items["q-pages-alias"]["details"]["question"]["rows"][0]["proposed"] == "home")
    else:
        check("root urlSuffix applied", new_state["pages"][101][1]["urlSuffix"] == ".html")
        check("social pages copied by title, old order", new_state["modules"][21][1]["pages"] == "105,104" and new_state["modules"][21][1]["orderPages"] == "105,104")
        check("hero section applied", new_state["articles"][31][1]["inColumn"] == "hero_section")
        check("similar field copied automatically (description)", home["description"] == "Welcome to MMUK", home["description"])
        check("protected field untouched (published)", home["published"] == "")
        check("both questions were asked", set(seen) == {"q-pages-alias", "q-pages-searchable-new"}, str(seen))
        check("approved sensitive field applied (alias)", home["alias"] == "home", home["alias"])
        check("operator value applied to every page (searchable)", all(p[1]["searchable"] == "yes" for p in new_state["pages"].values()))
        check("no problems", report["tiles"]["problems"] == 0, str(report["tiles"]))
        check("after-screenshots exist", "after" in items["social-icons"]["evidence"])
        check("verification pass: applied changes re-compare identical", items["verification"]["status"] == "ALREADY_OK", items["verification"]["message"])
        pub = items["public-check"]
        check("public-side check ran against both public portals and matches", pub["status"] == "ALREADY_OK", pub["message"][:160])
        check("backup written before changes", (tmp / "runs" / "cfg-e2e" / "backup" / "pages-102.json").exists())
        if expire:
            check("session expiry recovered by re-login", new_state["expired"] == 1, f"expired={new_state['expired']}")
    if sso:
        check("old backend found under /xxxx/contao, new under /contao",
              report["old_backend_url"] == old_origin + "/mmdk/contao" and report["new_backend_url"] == new_origin + "/contao",
              f"{report['old_backend_url']} | {report['new_backend_url']}")
        check("both backends were reached through the SSO sign-in", old_state["sso_redirects"] >= 1 and new_state["sso_redirects"] >= 1)
        check("Contao's own form used only where the backend asks for it", old_state["form_logins"] == 0 and new_state["form_logins"] >= 1,
              f"old={old_state['form_logins']} new={new_state['form_logins']}")
        await sso_extras(certs, tmp, check, log)
    log.write("RESULT " + ("ALL PASS" if all(checks) else "SOME FAILED") + "\n")
    log.close()


if __name__ == "__main__":
    out_file = sys.argv[1]
    try:
        asyncio.run(main(out_file, sys.argv[2] if len(sys.argv) > 2 else "APPLY_AUTO", "expire" in sys.argv[3:], "sso" in sys.argv[3:]))
    except Exception:
        Path(out_file).write_text("CRASH\n" + traceback.format_exc(), encoding="utf-8")
