package ir.shahab.newsassistant

import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Bundle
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
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject

/**
 * Step 1 prototype: sign in to Fantasy Premier League inside a WebView,
 * capture the bearer token the FPL web app uses (X-API-Authorization),
 * and read the pending team from /api/my-team/{entry}/.
 *
 * The token lives only in this process's memory. Nothing leaves the device
 * except the requests FPL's own site would make.
 */
class MainActivity : ComponentActivity() {

    companion object {
        private const val TAG = "HarkFPL"
        private const val FPL_ORIGIN = "https://fantasy.premierleague.com"
        private const val FPL_HOME = "$FPL_ORIGIN/"
        private const val FALLBACK_ENTRY = 10441329L
    }

    private lateinit var web: WebView
    private lateinit var resultView: WebView
    private lateinit var status: TextView

    @Volatile private var token: String? = null
    @Volatile private var tokenSource: String? = null
    @Volatile private var currentUrl: String = ""
    private var autoReadDone = false
    private var docStartSupported = false

    private val hookJs by lazy { assets.open("fpl_hook.js").bufferedReader().use { it.readText() } }
    private val readJs by lazy { assets.open("fpl_read_team.js").bufferedReader().use { it.readText() } }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val paper = Color.parseColor("#F7F4EE")
        val ink = Color.parseColor("#1F2421")
        val accent = Color.parseColor("#4E5F42")

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(paper)
            layoutDirection = View.LAYOUT_DIRECTION_RTL
        }
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(10), dp(6), dp(10), dp(6))
        }
        status = TextView(this).apply {
            text = "وارد حساب FPL شوید"
            setTextColor(ink)
            textSize = 13f
            typeface = Typeface.DEFAULT_BOLD
        }
        val readBtn = Button(this).apply {
            text = "خواندن تیم"
            setTextColor(Color.WHITE)
            setBackgroundColor(accent)
            setOnClickListener { readTeam() }
        }
        val logoutBtn = Button(this).apply {
            text = "خروج/ورود مجدد"
            setOnClickListener { logout() }
        }
        bar.addView(status, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        bar.addView(readBtn, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(6) })
        bar.addView(logoutBtn, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(6) })

        val stack = FrameLayout(this)
        web = WebView(this)
        resultView = WebView(this).apply { visibility = View.GONE }
        stack.addView(web, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        stack.addView(resultView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        root.addView(bar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        root.addView(stack, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        setContentView(root)

        // Edge-to-edge is forced on targetSdk 35: keep content clear of system bars and the keyboard.
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val b = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            WindowInsetsCompat.CONSUMED
        }

        setupWebView()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    resultView.visibility == View.VISIBLE -> resultView.visibility = View.GONE
                    web.canGoBack() -> web.goBack()
                    else -> { isEnabled = false; onBackPressedDispatcher.onBackPressed() }
                }
            }
        })

        web.loadUrl(FPL_HOME)
    }

    @SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
    private fun setupWebView() {
        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.loadWithOverviewMode = true
        s.useWideViewPort = true
        s.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        // Chrome-like UA: drop the WebView markers that some login pages dislike.
        s.userAgentString = s.userAgentString
            .replace("; wv)", ")")
            .replace(Regex("Version/\\d+(\\.\\d+)* "), "")

        val cm = CookieManager.getInstance()
        cm.setAcceptCookie(true)
        cm.setAcceptThirdPartyCookies(web, true)

        val allowed = setOf(FPL_ORIGIN)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            // Exposed only to fantasy.premierleague.com frames.
            WebViewCompat.addWebMessageListener(web, "HarkBridge", allowed) { _, message, sourceOrigin, isMainFrame, _ ->
                if (isMainFrame && sourceOrigin.toString().trimEnd('/') == FPL_ORIGIN) {
                    message.data?.let { handleMessage(it) }
                }
            }
        } else {
            // Old WebView fallback: same JS API, origin checked against the last known URL.
            web.addJavascriptInterface(object {
                @JavascriptInterface
                fun postMessage(msg: String) {
                    if (currentUrl.startsWith(FPL_ORIGIN)) runOnUiThread { handleMessage(msg) }
                }
            }, "HarkBridge")
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            WebViewCompat.addDocumentStartJavaScript(web, hookJs + "\n" + readJs, allowed)
            docStartSupported = true
        }

        web.webChromeClient = WebChromeClient()
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                val scheme = uri.scheme ?: return true
                if (scheme == "http" || scheme == "https") return false
                // intent:, mailto: etc. go to the system
                return try { startActivity(Intent(Intent.ACTION_VIEW, uri)); true } catch (e: Exception) { true }
            }

            override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) {
                currentUrl = url
            }

            override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
                currentUrl = url
                if (url.startsWith(FPL_ORIGIN)) injectLate(view)
            }

            override fun onPageFinished(view: WebView, url: String) {
                currentUrl = url
                if (url.startsWith(FPL_ORIGIN)) injectLate(view)
                if (token == null) {
                    setStatus(
                        if (Uri.parse(url).host?.startsWith("account.") == true) "در حال ورود… (ایمیل و رمز)"
                        else "وارد حساب FPL شوید"
                    )
                }
            }
        }
    }

    /** Fallback / re-scan after load (idempotent in the hook). */
    private fun injectLate(view: WebView) {
        view.evaluateJavascript(hookJs + "\n" + readJs, null)
    }

    private fun handleMessage(raw: String) {
        val msg = try { JSONObject(raw) } catch (e: Exception) { return }
        when (msg.optString("type")) {
            "hooked" -> Log.d(TAG, "hook installed on ${msg.optString("href")}")
            "token" -> {
                val t = msg.optString("token")
                if (t.isNotBlank()) {
                    val first = token == null
                    token = t
                    tokenSource = msg.optString("source")
                    // never log the token itself
                    Log.d(TAG, "token captured via $tokenSource (len ${t.length})")
                    setStatus("✓ توکن دریافت شد (${tokenSource})")
                    if (first && !autoReadDone) { autoReadDone = true; readTeam() }
                }
            }
            "result" -> showResult(msg)
            "error" -> showError(msg)
        }
    }

    private fun readTeam() {
        if (!currentUrl.startsWith(FPL_ORIGIN)) {
            setStatus("اول وارد fantasy.premierleague.com شوید")
            return
        }
        setStatus("در حال خواندن تیم…")
        val tok = token?.let { JSONObject.quote(it) } ?: "null"
        web.evaluateJavascript(
            "(function(){ if(!window.__hkReadTeam){ $readJs } window.__hkReadTeam($tok, $FALLBACK_ENTRY); })();",
            null
        )
    }

    private fun logout() {
        token = null
        tokenSource = null
        autoReadDone = false
        resultView.visibility = View.GONE
        CookieManager.getInstance().removeAllCookies(null)
        CookieManager.getInstance().flush()
        WebStorage.getInstance().deleteAllData()
        web.clearCache(false)
        web.clearHistory()
        setStatus("خارج شدید — دوباره وارد شوید")
        web.loadUrl(FPL_HOME)
    }

    private fun setStatus(s: String) = runOnUiThread { status.text = s }

    private fun esc(s: String) = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    private fun showError(msg: JSONObject) {
        val step = msg.optString("step")
        val st = msg.optInt("status", 0)
        setStatus("خطا در $step ($st)")
        renderHtml(
            "<h2>خطا</h2><p>مرحله: <b>${esc(step)}</b> — وضعیت HTTP: $st</p>" +
                "<p>توکن: ${if (token != null) "دارد (${esc(tokenSource ?: "")})" else "ندارد"}</p>" +
                "<pre>${esc(msg.optJSONObject("detail")?.toString(2) ?: msg.optString("detail"))}</pre>" +
                "<p>اگر خطای 401/403 است: «خروج/ورود مجدد» را بزنید و دوباره با ایمیل و رمز وارد شوید.</p>"
        )
    }

    private fun showResult(r: JSONObject) {
        val picks = r.optJSONArray("picks")
        val tr = r.optJSONObject("transfers")
        val sb = StringBuilder()
        sb.append("<h2>${esc(r.optString("teamName", "تیم من"))}</h2>")
        sb.append("<p class=m>کد تیم: <b>${r.optLong("entry")}</b> (${esc(r.optString("entrySource"))})")
        r.optJSONObject("player")?.let { sb.append(" — ${esc(it.optString("first_name"))} ${esc(it.optString("last_name"))}") }
        r.optJSONObject("nextEvent")?.let { sb.append("<br>هفته بعد: GW${it.optInt("id")} — مهلت ${esc(it.optString("deadline"))} (UTC)") }
        sb.append("</p>")
        if (tr != null) {
            sb.append("<div class=t>بانک: <b>${"%.1f".format(tr.optInt("bank") / 10.0)}</b> | ")
            sb.append("ارزش تیم: <b>${"%.1f".format(tr.optInt("value") / 10.0)}</b> | ")
            sb.append("نقل‌وانتقال انجام‌شده: <b>${tr.optInt("made")}</b> از <b>${if (tr.isNull("limit")) "∞" else tr.optInt("limit").toString()}</b> | ")
            sb.append("هزینه: <b>${tr.optInt("cost")}</b> امتیاز | وضعیت: ${esc(tr.optString("status"))}</div>")
        }
        sb.append("<table><tr><th>#</th><th>بازیکن</th><th>پست</th><th>تیم</th><th>id</th><th>نقش</th></tr>")
        if (picks != null) for (i in 0 until picks.length()) {
            val p = picks.getJSONObject(i)
            val pos = p.optInt("position")
            if (pos == 12) sb.append("<tr><td colspan=6 class=b>نیمکت (به ترتیب)</td></tr>")
            val role = when {
                p.optBoolean("is_captain") -> "کاپیتان (C)"
                p.optBoolean("is_vice_captain") -> "معاون (V)"
                pos > 11 -> "نیمکت ${pos - 11}"
                else -> ""
            }
            sb.append("<tr${if (pos > 11) " class=bench" else ""}><td>$pos</td><td dir=ltr>${esc(p.optString("name"))}</td>")
            sb.append("<td>${esc(p.optString("pos"))}</td><td>${esc(p.optString("team"))}</td><td>${p.optInt("element")}</td><td>$role</td></tr>")
        }
        sb.append("</table>")
        r.optJSONArray("chips")?.let { c ->
            val list = (0 until c.length()).map { c.getJSONObject(it) }
                .joinToString("، ") { "${it.optString("name")}: ${it.optString("status")}" }
            if (list.isNotBlank()) sb.append("<p class=m>چیپ‌ها: ${esc(list)}</p>")
        }
        sb.append("<p class=m>منبع: /api/my-team (تیم در انتظار، قبل از مهلت). توکن فقط در حافظهٔ برنامه است.</p>")
        setStatus("✓ تیم خوانده شد (${picks?.length() ?: 0} بازیکن)")
        renderHtml(sb.toString())
    }

    private fun renderHtml(body: String) = runOnUiThread {
        val html = """
            <!doctype html><html dir="rtl" lang="fa"><head><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <style>
              body{font-family:sans-serif;background:#F7F4EE;color:#1F2421;margin:14px;line-height:1.6}
              h2{color:#4E5F42;margin:4px 0 8px}
              .m{color:#5B615C;font-size:13px}
              .t{background:#E4E9DC;border-radius:10px;padding:8px 10px;font-size:14px;margin:8px 0}
              table{width:100%;border-collapse:collapse;font-size:14px;background:#FFFDF9;border-radius:10px}
              th,td{padding:6px 5px;border-bottom:1px solid #EFEBE3;text-align:right}
              th{color:#4E5F42}
              tr.bench td{color:#5B615C}
              td.b{background:#EFEBE3;font-weight:bold}
              pre{white-space:pre-wrap;direction:ltr;text-align:left;background:#EFEBE3;padding:8px;border-radius:8px}
              button{margin-top:12px}
            </style></head><body>$body
            <p class=m>برای بازگشت به سایت FPL دکمهٔ بازگشت را بزنید.</p></body></html>
        """.trimIndent()
        resultView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
        resultView.visibility = View.VISIBLE
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    override fun onDestroy() {
        token = null
        web.destroy()
        resultView.destroy()
        super.onDestroy()
    }
}
