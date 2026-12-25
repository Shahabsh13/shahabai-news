"""
Unit tests for the WebView JS (fpl_hook.js + fpl_read_team.js) against a mocked
fantasy.premierleague.com page in headless Chromium (Playwright). No network:
every request to the FPL origin is answered by route handlers below.

The mocked SPA reproduces what the real FPL bundle does (checked 2026-12-26):
  const {fetch: orig} = window;
  window.fetch = async (url, init = {}) => { ...init.headers['X-API-Authorization'] = `Bearer ${tok}` ...; return orig(url, init) }

Run:  python3 android/tests/test_fpl_hook.py
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "app", "src", "main", "assets")
HOOK = open(os.path.join(ASSETS, "fpl_hook.js"), encoding="utf-8").read()
READ = open(os.path.join(ASSETS, "fpl_read_team.js"), encoding="utf-8").read()

ORIGIN = "https://fantasy.premierleague.com"
TOKEN = "eyJhbGciOiJSUzI1NiJ9.TESTPAYLOAD.signature-1234567890"
LS_KEY = "oidc.user:https://account.premierleague.com/as:bfcbaf69-aade-4c1b-8f00-c1cb8a193030"

# Bridge stub, installed before everything (plays the role of addWebMessageListener).
BRIDGE = "window.__msgs=[];window.HarkBridge={postMessage:function(s){window.__msgs.push(JSON.parse(s));}};"

SPA_FETCH = """
<script>
  (function(){
    const {fetch: orig} = window;
    window.fetch = async (...a) => {
      let [u, n = {}] = a;
      if (/^(https:\\/\\/fantasy\\.premierleague\\.com)?\\/api\\//.test(String(u))) {
        const tok = window.__spaToken;
        if (tok) n.headers = {...n.headers, 'X-API-Authorization': `Bearer ${tok}`};
      }
      return orig(u, n);
    };
  })();
</script>"""

SPA_XHR = """
<script>
  window.__doXhr = function(){
    var x = new XMLHttpRequest(); x.open('GET','/api/me/');
    x.setRequestHeader('X-API-Authorization','Bearer ' + window.__spaToken); x.send();
  };
</script>"""

PICKS = [{"element": 100 + i, "position": i, "multiplier": 2 if i == 5 else (1 if i <= 11 else 0),
          "is_captain": i == 5, "is_vice_captain": i == 6, "selling_price": 50, "purchase_price": 50}
         for i in range(1, 16)]
API = {
    "/api/me/": {"player": {"entry": 10441329, "first_name": "Shahab", "last_name": "S"}},
    "/api/my-team/10441329/": {"picks": PICKS, "chips": [{"name": "wildcard", "status_for_entry": "available"}],
                                "transfers": {"cost": 4, "status": "cost", "limit": 1, "made": 2, "bank": 7, "value": 1003}},
    "/api/entry/10441329/": {"name": "Shahab XI"},
    "/api/bootstrap-static/": {
        "teams": [{"id": 1, "short_name": "MUN"}],
        "element_types": [{"id": 3, "singular_name_short": "MID"}],
        "elements": [{"id": 100 + i, "web_name": f"Player{i}", "team": 1, "element_type": 3} for i in range(1, 16)],
        "events": [{"id": 18, "is_next": True, "deadline_time": "2026-12-27T11:00:00Z"}],
    },
}

seen_headers = []


def route(page, body_html):
    def handler(r):
        url = r.request.url
        path = url[len(ORIGIN):].split("?")[0] if url.startswith(ORIGIN) else None
        if path in ("/", "/index.html"):
            return r.fulfill(status=200, content_type="text/html", body=body_html)
        if path and path.startswith("/api/"):
            h = r.request.headers
            seen_headers.append((path, h.get("x-api-authorization")))
            if path.startswith("/api/me/") or path.startswith("/api/my-team/"):
                if h.get("x-api-authorization") != f"Bearer {TOKEN}":
                    return r.fulfill(status=403, content_type="application/json",
                                     body=json.dumps({"detail": "Authentication credentials were not provided."}))
            if path in API:
                return r.fulfill(status=200, content_type="application/json", body=json.dumps(API[path]))
            return r.fulfill(status=404, body="{}")
        return r.fulfill(status=204, body="")
    page.route("**/*", handler)


def msgs(page, kind):
    return [m for m in page.evaluate("window.__msgs") if m.get("type") == kind]


results = []


def check(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1) Document-start injection: hook wraps native fetch BEFORE the SPA captures it.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE); pg.add_init_script(HOOK + "\n" + READ)
    route(pg, "<html><body>" + SPA_FETCH + "</body></html>")
    pg.goto(ORIGIN + "/")
    pg.evaluate(f"window.__spaToken={json.dumps(TOKEN)}; fetch('/api/me/')")
    pg.wait_for_timeout(300)
    t = msgs(pg, "token")
    check("doc-start: token captured from SPA fetch header", t and t[-1]["token"] == TOKEN, t)
    check("doc-start: source is fetch:x-api-authorization", t and t[-1]["source"].lower().startswith("fetch") and "x-api-authorization" in t[-1]["source"].lower(), t)
    ctx.close()

    # 2) Late injection (evaluateJavascript after load): SPA wrapper already installed.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE)
    route(pg, "<html><body>" + SPA_FETCH + "</body></html>")
    pg.goto(ORIGIN + "/")
    pg.evaluate(HOOK + "\n" + READ)
    pg.evaluate(f"window.__spaToken={json.dumps(TOKEN)}; fetch('/api/me/', {{}})")
    pg.wait_for_timeout(300)
    t = msgs(pg, "token")
    check("late: token captured after SPA mutates init.headers", t and t[-1]["token"] == TOKEN, t)
    ctx.close()

    # 3) Storage: oidc-client user already in localStorage (returning user).
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE)
    user = {"access_token": TOKEN, "expires_at": 4102444800, "token_type": "Bearer"}
    pg.add_init_script(f"localStorage.setItem({json.dumps(LS_KEY)}, {json.dumps(json.dumps(user))});")
    pg.add_init_script(HOOK)
    route(pg, "<html><body>hi</body></html>")
    pg.goto(ORIGIN + "/")
    pg.wait_for_timeout(200)
    t = msgs(pg, "token")
    check("storage: token read from oidc.user localStorage", t and t[0]["token"] == TOKEN and t[0]["source"] == "localStorage", t)
    ctx.close()

    # 3b) Expired stored token is ignored; storage write after login callback is picked up.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE)
    old = {"access_token": "OLD" + TOKEN, "expires_at": 1000}
    pg.add_init_script(f"localStorage.setItem({json.dumps(LS_KEY)}, {json.dumps(json.dumps(old))});")
    pg.add_init_script(HOOK)
    route(pg, "<html><body>hi</body></html>")
    pg.goto(ORIGIN + "/")
    pg.wait_for_timeout(150)
    check("storage: expired token ignored", not msgs(pg, "token"), msgs(pg, "token"))
    pg.evaluate(f"localStorage.setItem({json.dumps(LS_KEY)}, {json.dumps(json.dumps(user))})")
    pg.wait_for_timeout(150)
    t = msgs(pg, "token")
    check("storage: token captured when oidc user is written (login callback)", t and t[-1]["token"] == TOKEN, t)
    ctx.close()

    # 4) Cookie fallback ACCESS_TOKEN.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE); pg.add_init_script(f"document.cookie='ACCESS_TOKEN={TOKEN}; path=/';")
    pg.add_init_script(HOOK)
    route(pg, "<html><body>hi</body></html>")
    pg.goto(ORIGIN + "/")
    pg.wait_for_timeout(150)
    t = msgs(pg, "token")
    check("cookie: ACCESS_TOKEN fallback", t and t[0]["token"] == TOKEN and t[0]["source"] == "cookie", t)
    ctx.close()

    # 5) XHR.setRequestHeader.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE); pg.add_init_script(HOOK)
    route(pg, "<html><body>" + SPA_XHR + "</body></html>")
    pg.goto(ORIGIN + "/")
    pg.evaluate(f"window.__spaToken={json.dumps(TOKEN)}; __doXhr()")
    pg.wait_for_timeout(200)
    t = msgs(pg, "token")
    check("xhr: token captured from setRequestHeader", t and t[-1]["token"] == TOKEN and t[-1]["source"].startswith("xhr"), t)
    ctx.close()

    # 6) Idempotent: injecting twice does not double-wrap or re-send the same token.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE); pg.add_init_script(HOOK)
    route(pg, "<html><body>" + SPA_FETCH + "</body></html>")
    pg.goto(ORIGIN + "/")
    pg.evaluate(HOOK); pg.evaluate(HOOK)
    pg.evaluate(f"window.__spaToken={json.dumps(TOKEN)}; fetch('/api/me/'); fetch('/api/me/')")
    pg.wait_for_timeout(300)
    check("idempotent: one token message for repeated requests", len(msgs(pg, "token")) == 1, msgs(pg, "token"))
    ctx.close()

    # 7) Read team end-to-end against mocked API (with header) + 403 path without token.
    ctx = b.new_context(); pg = ctx.new_page()
    pg.add_init_script(BRIDGE); pg.add_init_script(HOOK + "\n" + READ)
    route(pg, "<html><body>" + SPA_FETCH + "</body></html>")
    pg.goto(ORIGIN + "/")
    pg.evaluate(f"window.__hkReadTeam({json.dumps(TOKEN)}, 10441329)")
    pg.wait_for_timeout(500)
    r = msgs(pg, "result")
    ok = bool(r)
    if ok:
        r = r[-1]
        check("read: entry from /api/me", r["entry"] == 10441329 and r["entrySource"] == "api/me", r)
        check("read: team name", r["teamName"] == "Shahab XI", r)
        check("read: 15 picks mapped to names", len(r["picks"]) == 15 and r["picks"][0]["name"] == "Player1" and r["picks"][0]["team"] == "MUN", r["picks"][:2])
        check("read: captain/vice", [x["position"] for x in r["picks"] if x["is_captain"]] == [5] and [x["position"] for x in r["picks"] if x["is_vice_captain"]] == [6])
        check("read: transfers {bank,limit,made,cost}", r["transfers"]["bank"] == 7 and r["transfers"]["limit"] == 1 and r["transfers"]["made"] == 2 and r["transfers"]["cost"] == 4, r["transfers"])
        check("read: next deadline", r["nextEvent"]["id"] == 18)
        auth_sent = [h for (path, h) in seen_headers if path == "/api/my-team/10441329/"]
        check("read: my-team request carried X-API-Authorization", auth_sent and auth_sent[-1] == f"Bearer {TOKEN}", auth_sent)
    else:
        check("read: result message", False, pg.evaluate("window.__msgs"))
    pg.evaluate("window.__msgs=[]; window.__hkToken=null; window.__hkReadTeam(null, 10441329)")
    pg.wait_for_timeout(400)
    e = msgs(pg, "error")
    check("read without token: reports my-team 403 error", e and e[-1]["step"] == "my-team" and e[-1]["status"] == 403, pg.evaluate("window.__msgs"))
    ctx.close()

    b.close()

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
