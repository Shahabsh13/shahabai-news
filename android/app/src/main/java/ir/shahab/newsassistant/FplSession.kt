package ir.shahab.newsassistant

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * Fantasy Premier League sign-in inside the app (step 1 hook, reused):
 *  - login(): a full-screen FPL WebView over the site; when the token is captured it closes by itself.
 *  - getTeam(): /api/me/ + /api/my-team/{entry}/ with X-API-Authorization, natively; when the token is
 *    expired or refused, FPL is loaded in a hidden WebView so its own oidc client can renew the session,
 *    and the request is repeated from inside that page.
 * The token is kept encrypted on the device (TokenStore) and sent only to fantasy.premierleague.com.
 */
class FplSession(private val act: Activity, private val host: Host) {

    interface Host {
        fun onFplState()
        fun onFplLogin(ok: Boolean)
        fun onFplTeam(rid: String, res: JSONObject)
    }

    companion object {
        private const val TAG = "NewsFPL"
        const val FPL_ORIGIN = "https://fantasy.premierleague.com"
        private const val FPL_HOME = "$FPL_ORIGIN/"
        private const val SILENT_TIMEOUT_MS = 30_000L
    }

    private enum class Mode { NONE, LOGIN, SILENT }

    val store = TokenStore(act)
    private val ui = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private var mode = Mode.NONE
    private var web: WebView? = null
    private lateinit var overlay: LinearLayout
    private lateinit var title: TextView
    @Volatile private var currentUrl = ""
    private val hookJs by lazy { act.assets.open("fpl_hook.js").bufferedReader().use { it.readText() } }
    private val readJs by lazy { act.assets.open("fpl_read_team.js").bufferedReader().use { it.readText() } }

    // silent renew: waiters for a fresh token, and a pending in-page team read
    private val silentWaiters = ArrayList<(String?) -> Unit>()
    private var silentTimeout: Runnable? = null
    private val rawWaiters = HashMap<String, (JSONObject) -> Unit>()
    /** Chrome-like UA (no WebView markers), read once on the UI thread */
    private val ua: String = try {
        WebSettings.getDefaultUserAgent(act).replace("; wv)", ")").replace(Regex("Version/\\d+(\\.\\d+)* "), "")
    } catch (e: Exception) { "Mozilla/5.0 (Linux; Android) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36" }

    /** the view that holds the FPL WebView; added above the site by MainActivity */
    fun buildOverlay(paper: Int, ink: Int, accent: Int): View {
        overlay = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(paper)
            layoutDirection = View.LAYOUT_DIRECTION_RTL
            visibility = View.GONE
            isClickable = true
        }
        val bar = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), dp(8), dp(8), dp(8))
        }
        title = TextView(act).apply {
            text = "ورود به FPL"
            setTextColor(ink); textSize = 16f; typeface = Typeface.DEFAULT_BOLD
        }
        val close = Button(act).apply {
            text = "بستن"
            setTextColor(accent)
            setBackgroundColor(Color.TRANSPARENT)
            setOnClickListener { cancelLogin() }
        }
        val hint = TextView(act).apply {
            text = "با ایمیل و رمز حساب Premier League وارد شو (ورود با گوگل اینجا کار نمی‌کند). بعد از ورود، این صفحه خودش بسته می‌شود."
            setTextColor(ink); textSize = 12.5f; alpha = 0.75f
            setPadding(dp(14), 0, dp(14), dp(8))
        }
        bar.addView(title, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        bar.addView(close)
        overlay.addView(bar)
        overlay.addView(hint)
        overlay.addView(FrameLayout(act).apply { id = View.generateViewId(); tag = "fplhost" },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        return overlay
    }

    private fun dp(v: Int) = (v * act.resources.displayMetrics.density).toInt()

    // ---------- state ----------
    fun stateJson(): JSONObject {
        val t = store.load()
        val logged = t != null || store.everLoggedIn()
        val exp = t == null || t.expMs in 1 until System.currentTimeMillis()
        return JSONObject()
            .put("loggedIn", logged)
            .put("expired", logged && (store.expired || (t == null)))
            .put("tokenExpired", logged && exp)
            .put("entry", if (store.entry > 0) store.entry else JSONObject.NULL)
    }

    val loginVisible get() = mode == Mode.LOGIN && overlay.visibility == View.VISIBLE

    // ---------- FPL WebView ----------
    @SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
    private fun ensureWeb(): WebView {
        web?.let { return it }
        val w = WebView(act)
        val s = w.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.loadWithOverviewMode = true
        s.useWideViewPort = true
        s.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        // Chrome-like UA: drop the WebView markers that some login pages dislike.
        s.userAgentString = ua
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(w, true)
        val allowed = setOf(FPL_ORIGIN)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(w, "HarkBridge", allowed) { _, message, sourceOrigin, isMainFrame, _ ->
                if (isMainFrame && sourceOrigin.toString().trimEnd('/') == FPL_ORIGIN) message.data?.let { onMessage(it) }
            }
        } else {
            w.addJavascriptInterface(object {
                @JavascriptInterface
                fun postMessage(msg: String) { if (currentUrl.startsWith(FPL_ORIGIN)) ui.post { onMessage(msg) } }
            }, "HarkBridge")
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            WebViewCompat.addDocumentStartJavaScript(w, hookJs + "\n" + readJs, allowed)
        }
        w.webChromeClient = WebChromeClient()
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val scheme = request.url.scheme ?: return true
                if (scheme == "http" || scheme == "https") return false
                return try { act.startActivity(Intent(Intent.ACTION_VIEW, request.url)); true } catch (e: Exception) { true }
            }
            override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) { currentUrl = url }
            override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
                currentUrl = url; if (url.startsWith(FPL_ORIGIN)) inject(view)
            }
            override fun onPageFinished(view: WebView, url: String) {
                currentUrl = url
                if (url.startsWith(FPL_ORIGIN)) {
                    inject(view)
                    if (mode == Mode.SILENT) ui.postDelayed({ probeToken() }, 2500)
                }
            }
        }
        (overlay.findViewWithTag<FrameLayout>("fplhost")).addView(w,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        web = w
        return w
    }

    private fun inject(view: WebView) { view.evaluateJavascript(hookJs + "\n" + readJs, null) }

    /** in silent mode: a token already sitting in the page (same token as before does not re-post) */
    private fun probeToken() {
        val w = web ?: return
        if (mode != Mode.SILENT || !currentUrl.startsWith(FPL_ORIGIN)) return
        w.evaluateJavascript("(function(){try{window.__hkScan&&window.__hkScan();}catch(e){}return window.__hkToken||'';})()") { v ->
            val t = v?.trim('"')?.takeIf { it.length > 20 && it != "null" } ?: return@evaluateJavascript
            val exp = TokenStore.jwtExpMs(t)
            if (exp == 0L || exp > System.currentTimeMillis() + 30_000) gotToken(t, 0L)
        }
    }

    private fun onMessage(raw: String) {
        val m = try { JSONObject(raw) } catch (e: Exception) { return }
        when (m.optString("type")) {
            "token" -> {
                val t = m.optString("token")
                if (t.length > 20) gotToken(t, m.optLong("exp", 0L) * 1000L)
            }
            "raw" -> {
                val rid = m.optString("rid")
                rawWaiters.remove(rid)?.invoke(m)
            }
        }
    }

    private fun gotToken(t: String, expHint: Long) {
        var exp = if (expHint > 0) expHint else TokenStore.jwtExpMs(t)
        if (exp <= 0) exp = System.currentTimeMillis() + 30 * 60_000L
        if (exp < System.currentTimeMillis()) return
        val prev = store.load()
        store.save(TokenStore.Tok(t, exp))
        store.expired = false
        Log.d(TAG, "token captured (len ${t.length})")   // never log the token itself
        if (mode == Mode.LOGIN) {
            if (silentWaiters.isNotEmpty()) { val ws = ArrayList(silentWaiters); silentWaiters.clear(); ws.forEach { it(t) } }
            ui.postDelayed({ if (mode == Mode.LOGIN) { hideOverlay(); host.onFplState(); host.onFplLogin(true) } }, 700)
        } else if (mode == Mode.SILENT) {
            finishSilent(t)
        } else if (prev?.token != t) host.onFplState()
    }

    // ---------- login / logout ----------
    fun login() {
        mode = Mode.LOGIN
        overlay.visibility = View.VISIBLE
        overlay.bringToFront()
        val w = ensureWeb()
        if (!currentUrl.startsWith(FPL_ORIGIN)) w.loadUrl(FPL_HOME) else w.reload()
    }

    fun cancelLogin() {
        if (mode != Mode.LOGIN) { hideOverlay(); return }
        hideOverlay()
        if (silentWaiters.isNotEmpty()) { val ws = ArrayList(silentWaiters); silentWaiters.clear(); ws.forEach { it(null) } }
        host.onFplLogin(false)
    }

    private fun hideOverlay() {
        mode = Mode.NONE
        overlay.visibility = View.GONE
    }

    /** back inside the login screen: FPL page history first, then close */
    fun back() {
        val w = web
        if (w != null && w.canGoBack()) w.goBack() else cancelLogin()
    }

    fun logout() {
        store.clearAll()
        CookieManager.getInstance().removeAllCookies(null)
        CookieManager.getInstance().flush()
        WebStorage.getInstance().deleteOrigin(FPL_ORIGIN)
        WebStorage.getInstance().deleteOrigin("https://account.premierleague.com")
        web?.let { it.loadUrl("about:blank"); it.clearHistory() }
        currentUrl = ""
        host.onFplState()
    }

    // ---------- silent renew ----------
    private fun silentToken(cb: (String?) -> Unit) {
        silentWaiters.add(cb)
        if (mode == Mode.SILENT && silentWaiters.size > 1) return
        if (mode == Mode.LOGIN) return   // the login screen will deliver
        mode = Mode.SILENT
        overlay.visibility = View.INVISIBLE   // laid out (so the page runs) but not shown
        val w = ensureWeb()
        w.loadUrl(FPL_HOME)
        silentTimeout?.let { ui.removeCallbacks(it) }
        silentTimeout = Runnable { finishSilent(null) }.also { ui.postDelayed(it, SILENT_TIMEOUT_MS) }
    }

    private fun finishSilent(tok: String?) {
        silentTimeout?.let { ui.removeCallbacks(it) }; silentTimeout = null
        if (mode == Mode.SILENT && tok == null) hideOverlay()
        if (mode == Mode.SILENT && tok != null) { mode = Mode.NONE; overlay.visibility = View.GONE }
        val ws = ArrayList(silentWaiters); silentWaiters.clear()
        ws.forEach { it(tok) }
    }

    // ---------- team ----------
    fun getTeam(rid: String) {
        if (!store.everLoggedIn() && store.load() == null) {
            host.onFplTeam(rid, JSONObject().put("ok", false).put("error", "notlogged")); return
        }
        val t = store.load()
        if (t != null && t.expMs > System.currentTimeMillis() + 60_000) {
            io.execute {
                val r = fetchNative(t.token)
                ui.post {
                    when (r.optString("error")) {
                        "" -> deliver(rid, r)
                        else -> viaPage(rid)   // refused / blocked / offline: let FPL's page renew and retry from inside it
                    }
                }
            }
        } else viaPage(rid)
    }

    private fun deliver(rid: String, r: JSONObject) {
        if (r.optBoolean("ok")) {
            store.expired = false
            r.optJSONObject("me")?.optLong("entry")?.let { if (it > 0) store.entry = it }
            try { FplData.saveTeam(act, r) } catch (e: Exception) {}   // 1.0.4: squad for lineup warnings / player alerts
        }
        host.onFplTeam(rid, r)
        host.onFplState()
    }

    private fun viaPage(rid: String) {
        silentToken { tok ->
            if (tok == null) {
                store.expired = true
                deliver(rid, JSONObject().put("ok", false).put("error", "expired"))
                return@silentToken
            }
            io.execute {
                val r = fetchNative(tok)
                ui.post {
                    if (r.optBoolean("ok")) deliver(rid, r)
                    else if (r.optString("error") == "auth") { store.expired = true; deliver(rid, JSONObject().put("ok", false).put("error", "expired")) }
                    else readInPage(rid, tok)
                }
            }
        }
    }

    /** the request made by FPL's own page (cookies, same origin) — the path that worked in step 1 */
    private fun readInPage(rid: String, tok: String) {
        val w = ensureWeb()
        if (!currentUrl.startsWith(FPL_ORIGIN)) { deliver(rid, JSONObject().put("ok", false).put("error", "network")); return }
        val prid = "p" + System.nanoTime()
        val timeout = Runnable { rawWaiters.remove(prid)?.invoke(JSONObject().put("ok", false).put("step", "timeout")) }
        rawWaiters[prid] = { m ->
            ui.removeCallbacks(timeout)
            if (m.optBoolean("ok")) {
                deliver(rid, JSONObject().put("ok", true).put("me", m.optJSONObject("me")).put("team", m.optJSONObject("team")).put("at", System.currentTimeMillis()))
            } else {
                val st = m.optInt("status")
                if (st == 401 || st == 403) store.expired = true
                deliver(rid, JSONObject().put("ok", false).put("error", if (st == 401 || st == 403) "expired" else "network").put("status", st))
            }
        }
        ui.postDelayed(timeout, 25_000)
        w.evaluateJavascript("(function(){ if(!window.__hkRawTeam){ $readJs } window.__hkRawTeam(${JSONObject.quote(tok)}, ${JSONObject.quote(prid)}); })();", null)
    }

    /** {ok:true, me, team, at} or {ok:false, error: auth|network|server, status} */
    private fun fetchNative(token: String): JSONObject {
        val me = apiGet("/api/me/", token)
        if (me.first != 200 || me.second == null) return fail(me.first, me.second)
        val pl = me.second!!.optJSONObject("player")
        val entry = pl?.optLong("entry") ?: 0L
        if (entry <= 0) return JSONObject().put("ok", false).put("error", "server").put("status", me.first)
        val team = apiGet("/api/my-team/$entry/", token)
        if (team.first != 200 || team.second == null || team.second!!.optJSONArray("picks") == null) return fail(team.first, team.second)
        val t = team.second!!
        return JSONObject().put("ok", true).put("at", System.currentTimeMillis())
            .put("me", JSONObject().put("entry", entry).put("first_name", pl!!.optString("first_name")).put("last_name", pl.optString("last_name")))
            .put("team", JSONObject().put("picks", t.optJSONArray("picks")).put("chips", t.optJSONArray("chips") ?: org.json.JSONArray())
                .put("transfers", t.optJSONObject("transfers") ?: JSONObject.NULL))
    }

    private fun fail(code: Int, body: JSONObject?): JSONObject {
        // 401/403 with an FPL JSON body = the token was refused; anything else (HTML challenge, offline) = network
        val err = if ((code == 401 || code == 403) && body != null) "auth" else if (code <= 0) "network" else if (body == null) "network" else "server"
        return JSONObject().put("ok", false).put("error", err).put("status", code)
    }

    private fun apiGet(path: String, token: String): Pair<Int, JSONObject?> = try {
        val c = URL(FPL_ORIGIN + path).openConnection() as HttpURLConnection
        c.connectTimeout = 15000; c.readTimeout = 20000
        c.setRequestProperty("Accept", "application/json")
        c.setRequestProperty("X-API-Authorization", "Bearer $token")
        c.setRequestProperty("User-Agent", ua)
        CookieManager.getInstance().getCookie(FPL_ORIGIN)?.let { c.setRequestProperty("Cookie", it) }
        val code = c.responseCode
        val text = (if (code in 200..299) c.inputStream else c.errorStream)?.bufferedReader()?.use { it.readText() } ?: ""
        code to (try { JSONObject(text) } catch (e: Exception) { null })
    } catch (e: Exception) { -1 to null }

    fun destroy() {
        web?.destroy(); web = null
        io.shutdown()
    }
}
