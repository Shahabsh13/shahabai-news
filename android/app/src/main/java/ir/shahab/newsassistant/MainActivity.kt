package ir.shahab.newsassistant

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.view.View
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.ScriptHandler
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * «دستیار خبری» 1.0: the news site full screen in a WebView, plus what a browser can't do —
 * FPL sign-in (FplSession), native notifications (Notify) and an update check (UpdateLogic).
 * The site talks to the app through window.NewsApp (assets/newsapp_bridge.js), injected only on the site's origin.
 */
class MainActivity : ComponentActivity(), FplSession.Host {

    companion object {
        const val SITE = NotifyLogic.SITE
        const val SITE_ORIGIN = "https://shahabsh13.github.io"
        private const val SITE_PATH = "/shahabai-news"
        const val EXTRA_URL = "url"
        const val APK_URL = "https://github.com/Shahabsh13/shahabai-news/releases/latest/download/news-assistant.apk"
        private const val RELEASE_API = "https://api.github.com/repos/Shahabsh13/shahabai-news/releases/latest"
    }

    private lateinit var root: FrameLayout
    private lateinit var web: WebView
    private lateinit var fpl: FplSession
    private val ui = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("app", Context.MODE_PRIVATE) }
    private var bridgeScript: ScriptHandler? = null
    private val bridgeJs by lazy { assets.open("newsapp_bridge.js").bufferedReader().use { it.readText() } }
    @Volatile private var siteUrl = ""
    private var pendingNotifyOn = false
    private var cacheFallbackTried = false
    private val notifyPrefsListener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
        if (key == Notify.KEY_LAST) ui.post { pushNotify() }
    }
    private var netCb: ConnectivityManager.NetworkCallback? = null

    private val askNotify = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (pendingNotifyOn || !prefs.getBoolean("notifyAsked", false)) {
            Notify.setOn(this, granted)
            if (granted) { Notify.post(this, NotifyLogic.Msg(NotifyLogic.CH_SYS, "دستیار خبری", "اعلان‌ها فعال شد ✅", SITE, "test")); showXiaomiCard() }
        }
        prefs.edit().putBoolean("notifyAsked", true).apply()
        pendingNotifyOn = false
        pushNotify()
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val dark = prefs.getBoolean("dark", false)
        val paper = Color.parseColor(if (dark) "#131614" else "#F6F4EF")

        // edge-to-edge on every version; the root's padding + colour paints behind the bars
        WindowCompat.setDecorFitsSystemWindows(window, false)
        @Suppress("DEPRECATION") run { window.statusBarColor = Color.TRANSPARENT; window.navigationBarColor = Color.TRANSPARENT }

        root = FrameLayout(this).apply { setBackgroundColor(paper) }
        web = WebView(this).apply { setBackgroundColor(paper) }
        root.addView(web, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        fpl = FplSession(this, this)
        root.addView(fpl.buildOverlay(Color.parseColor("#F6F4EF"), Color.parseColor("#1F2421"), Color.parseColor("#4E5F42")),
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val b = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            WindowInsetsCompat.CONSUMED
        }
        applyBars(dark, paper)

        setupWeb()
        Notify.channels(this)
        Notify.schedule(this)
        Deadlines.reschedule(this)
        watchNetwork()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    PhoneSettings.closeCard(root) -> {}
                    fpl.loginVisible -> fpl.back()
                    web.canGoBack() -> web.goBack()
                    else -> { isEnabled = false; onBackPressedDispatcher.onBackPressed(); isEnabled = true }
                }
            }
        })

        val start = intent?.getStringExtra(EXTRA_URL)?.takeIf { isSiteUrl(it) } ?: SITE
        // offline (or VPN off): open from what the WebView / service worker already saved
        if (!online()) web.settings.cacheMode = WebSettings.LOAD_CACHE_ELSE_NETWORK
        if (savedInstanceState == null) web.loadUrl(start) else web.restoreState(savedInstanceState)

        // first launch: ask for notifications (Android 13+); on older versions they are simply on
        if (!prefs.getBoolean("notifyAsked", false)) {
            if (Build.VERSION.SDK_INT >= 33 && !Notify.hasPermission(this)) ui.postDelayed({ askNotify.launch(Manifest.permission.POST_NOTIFICATIONS) }, 1500)
            else { prefs.edit().putBoolean("notifyAsked", true).apply(); Notify.setOn(this, true) }
        }
        ui.postDelayed({ checkUpdate() }, 5000)
        if (Notify.isOn(this)) ui.postDelayed({ showXiaomiCard() }, 2500)
    }

    override fun onResume() {
        super.onResume()
        Notify.p(this).registerOnSharedPreferenceChangeListener(notifyPrefsListener)
        // start / back in the foreground: one check now (news, FPL, widget); at most every 2 min
        Notify.checkNow(this)
        try { Deadlines.reschedule(this) } catch (e: Exception) {}   // e.g. back from the exact-alarm setting
        try { Widget.update(this) } catch (e: Exception) {}
        pushNotify()
    }

    override fun onPause() {
        Notify.p(this).unregisterOnSharedPreferenceChangeListener(notifyPrefsListener)
        super.onPause()
    }

    private fun showXiaomiCard(force: Boolean = false) {
        if (isFinishing) return
        PhoneSettings.showCard(this, root, prefs.getBoolean("dark", false), force)
    }

    // ---------- offline ----------
    private fun online(): Boolean = try {
        val cm = getSystemService(ConnectivityManager::class.java)
        val c = cm?.getNetworkCapabilities(cm.activeNetwork)
        c != null && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    } catch (e: Exception) { true }

    private fun watchNetwork() {
        try {
            val cm = getSystemService(ConnectivityManager::class.java) ?: return
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) { ui.post { netChanged(true) } }
                override fun onLost(network: Network) { ui.post { netChanged(online()) } }
            }
            cm.registerDefaultNetworkCallback(cb); netCb = cb
        } catch (e: Exception) {}
    }

    private fun netChanged(on: Boolean) {
        if (isFinishing) return
        if (on) { web.settings.cacheMode = WebSettings.LOAD_DEFAULT; cacheFallbackTried = false; Notify.checkNow(this) }
        else web.settings.cacheMode = WebSettings.LOAD_CACHE_ELSE_NETWORK
        push(JSONObject().put("type", "net").put("online", on))
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(EXTRA_URL)?.takeIf { isSiteUrl(it) }?.let {
            // the widget's plain tap only brings the app forward
            if (it == SITE && isSiteUrl(siteUrl)) return
            web.loadUrl(it)
        }
    }

    private fun isSiteUrl(u: String): Boolean = try {
        val x = Uri.parse(u); x.scheme == "https" && x.host == "shahabsh13.github.io" && (x.path ?: "").startsWith(SITE_PATH)
    } catch (e: Exception) { false }

    // ---------- site WebView ----------
    @SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
    private fun setupWeb() {
        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        s.setSupportMultipleWindows(true)
        s.javaScriptCanOpenWindowsAutomatically = true
        s.userAgentString = s.userAgentString + " NewsAssistantApp/" + BuildConfig.VERSION_NAME

        val allowed = setOf(SITE_ORIGIN)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(web, "NewsAppBridge", allowed) { _, message, origin, isMainFrame, _ ->
                if (isMainFrame && origin.toString().trimEnd('/') == SITE_ORIGIN) message.data?.let { onSiteMessage(it) }
            }
        } else {
            web.addJavascriptInterface(object {
                @JavascriptInterface
                fun postMessage(msg: String) { if (isSiteUrl(siteUrl)) ui.post { onSiteMessage(msg) } }
            }, "NewsAppBridge")
        }
        registerBridge()

        web.webChromeClient = object : WebChromeClient() {
            // target=_blank / window.open: the URL goes to the browser
            override fun onCreateWindow(view: WebView, isDialog: Boolean, isUserGesture: Boolean, resultMsg: Message): Boolean {
                val tmp = WebView(this@MainActivity)
                tmp.webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest): Boolean { openOutside(r.url); v.destroy(); return true }
                    override fun onPageStarted(v: WebView, url: String, favicon: android.graphics.Bitmap?) { openOutside(Uri.parse(url)); v.stopLoading(); v.destroy() }
                }
                (resultMsg.obj as WebView.WebViewTransport).webView = tmp
                resultMsg.sendToTarget()
                return true
            }
        }
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                if (!request.isForMainFrame) return false
                val u = request.url.toString()
                if (isSiteUrl(u)) return false
                openOutside(request.url); return true
            }
            override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) { siteUrl = url }
            override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) { siteUrl = url }
            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                // main page failed (no internet / VPN off, no service-worker copy yet): retry from the WebView cache once
                if (!request.isForMainFrame || !isSiteUrl(request.url.toString()) || cacheFallbackTried) return
                cacheFallbackTried = true
                view.settings.cacheMode = WebSettings.LOAD_CACHE_ONLY
                ui.post { view.loadUrl(request.url.toString()) }
                ui.postDelayed({ if (online()) view.settings.cacheMode = WebSettings.LOAD_DEFAULT else view.settings.cacheMode = WebSettings.LOAD_CACHE_ELSE_NETWORK }, 4000)
            }
            override fun onPageFinished(view: WebView, url: String) {
                siteUrl = url
                // old WebView without document-start scripts: inject now (the site listens for the "newsapp" event)
                if (bridgeScript == null && isSiteUrl(url)) view.evaluateJavascript(bridgeSource(), null)
                pushState()
            }
        }
    }

    private fun openOutside(u: Uri) {
        try { startActivity(Intent(Intent.ACTION_VIEW, u).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (e: Exception) {}
    }

    private fun stateJson(): JSONObject = JSONObject()
        .put("fpl", fpl.stateJson())
        .put("notify", notifyJson())
        .put("online", online())
        .put("version", BuildConfig.VERSION_NAME)

    /** notifications: on / permission, last background check, alert toggles, exact alarms, Xiaomi phone */
    private fun notifyJson(): JSONObject = JSONObject()
        .put("on", Notify.isOn(this)).put("perm", Notify.permState(this))
        .put("last", Notify.lastJson(this) ?: JSONObject.NULL)
        .put("alerts", Notify.alertsJson(this))
        .put("exact", Deadlines.exactAllowed(this))
        .put("xiaomi", PhoneSettings.isXiaomi())

    private fun bridgeSource(): String = bridgeJs
        .replace("__NA_STATE__", stateJson().toString())
        .replace("__NA_VERSION__", BuildConfig.VERSION_NAME)

    /** document-start copy of the bridge carries the current state, so the site knows it at first paint */
    private fun registerBridge() {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) return
        bridgeScript?.remove()
        bridgeScript = WebViewCompat.addDocumentStartJavaScript(web, bridgeSource(), setOf(SITE_ORIGIN))
    }

    private fun push(o: JSONObject) {
        if (!isSiteUrl(siteUrl)) return
        val js = o.toString().replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        web.evaluateJavascript("window.__newsAppPush&&window.__newsAppPush($js)", null)
    }

    private fun pushState() {
        registerBridge()
        push(JSONObject().put("type", "state").put("state", stateJson()))
    }

    private fun pushNotify() {
        registerBridge()
        push(JSONObject().put("type", "notify").put("on", Notify.isOn(this)).put("perm", Notify.permState(this)).put("state", stateJson()))
    }

    private fun onSiteMessage(raw: String) {
        val m = try { JSONObject(raw) } catch (e: Exception) { return }
        when (m.optString("cmd")) {
            "hello" -> pushState()
            "login" -> fpl.login()
            "logout" -> fpl.logout()
            "getTeam" -> fpl.getTeam(m.optString("rid"))
            "theme" -> {
                val dark = m.optBoolean("dark")
                val bg = try { Color.parseColor(m.optString("bg")) } catch (e: Exception) { Color.parseColor(if (dark) "#131614" else "#F6F4EF") }
                prefs.edit().putBoolean("dark", dark).apply()
                applyBars(dark, bg)
            }
            "notify" -> {
                m.optJSONArray("cats")?.let { Notify.setCats(this, jsonList(it)) }
                val on = m.optBoolean("on")
                if (on && !Notify.hasPermission(this) && Build.VERSION.SDK_INT >= 33) {
                    pendingNotifyOn = true
                    askNotify.launch(Manifest.permission.POST_NOTIFICATIONS)
                } else {
                    val was = Notify.isOn(this)
                    Notify.setOn(this, on)
                    if (on && !was) { Notify.post(this, NotifyLogic.Msg(NotifyLogic.CH_SYS, "دستیار خبری", "اعلان‌ها فعال شد ✅", SITE, "test")); showXiaomiCard() }
                    pushNotify()
                }
            }
            "notifyCats" -> m.optJSONArray("cats")?.let { Notify.setCats(this, jsonList(it)) }
            "alerts" -> { m.optJSONObject("alerts")?.let { Notify.setAlerts(this, it) }; pushNotify() }
            "checkNow" -> { Notify.checkNow(this, true); pushNotify() }
            "openSettings" -> when (val w = m.optString("what")) {
                "xiaomi" -> showXiaomiCard(true)
                else -> PhoneSettings.open(this, w)
            }
        }
    }

    private fun jsonList(a: JSONArray): List<String> = (0 until a.length()).map { a.optString(it) }.filter { it.isNotBlank() }

    private fun applyBars(dark: Boolean, bg: Int) {
        root.setBackgroundColor(bg)
        web.setBackgroundColor(bg)
        val c = WindowCompat.getInsetsController(window, root)
        c.isAppearanceLightStatusBars = !dark
        c.isAppearanceLightNavigationBars = !dark
    }

    // ---------- FplSession.Host ----------
    override fun onFplState() = pushState()
    override fun onFplLogin(ok: Boolean) { push(JSONObject().put("type", "login").put("ok", ok).put("state", stateJson())) }
    override fun onFplTeam(rid: String, res: JSONObject) { push(res.put("type", "team").put("rid", rid).put("state", stateJson())) }

    // ---------- update check (once a day) ----------
    private fun checkUpdate() {
        val now = System.currentTimeMillis()
        if (!UpdateLogic.shouldCheck(prefs.getLong("updLast", 0L), now)) return
        io.execute {
            val body = Notify.httpGet(RELEASE_API, mapOf("Accept" to "application/vnd.github+json")) ?: return@execute
            val tag = try { JSONObject(body).optString("tag_name") } catch (e: Exception) { return@execute }
            prefs.edit().putLong("updLast", now).apply()
            if (UpdateLogic.isNewer(tag, BuildConfig.VERSION_CODE)) ui.post { showUpdate(tag) }
        }
    }

    private fun showUpdate(tag: String) {
        if (isFinishing) return
        val v = tag.removePrefix("app-v")
        AlertDialog.Builder(this, R.style.DialogTheme)
            .setTitle("نسخه‌ی جدید اپ")
            .setMessage("نسخه‌ی $v آماده است (الان ${BuildConfig.VERSION_NAME}). فایل نصب در مرورگر دانلود می‌شود.")
            .setPositiveButton("دانلود") { _, _ -> openOutside(Uri.parse(APK_URL)) }
            .setNegativeButton("بعداً", null)
            .show()
    }

    override fun onDestroy() {
        try { netCb?.let { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(it) } } catch (e: Exception) {}
        fpl.destroy()
        web.destroy()
        io.shutdown()
        super.onDestroy()
    }
}
