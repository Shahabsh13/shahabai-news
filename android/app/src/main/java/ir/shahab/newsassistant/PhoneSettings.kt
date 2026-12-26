package ir.shahab.newsassistant

import android.app.Activity
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView

/**
 * Phone settings the background checks depend on: Xiaomi / Redmi / POCO (MIUI, HyperOS) Autostart and battery
 * «No restrictions», Android 12+ exact alarms, the app's notification settings. Each opener falls back to the
 * app's details page. Also the one-time card shown when notifications are on (Xiaomi phones).
 */
object PhoneSettings {
    fun isXiaomi(): Boolean = Build.MANUFACTURER.lowercase() in setOf("xiaomi", "redmi", "poco") ||
        Build.BRAND.lowercase() in setOf("xiaomi", "redmi", "poco")

    private fun tryStart(a: Activity, vararg intents: Intent): Boolean {
        for (i in intents) {
            try { a.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); return true } catch (e: Exception) {}
        }
        return false
    }

    private fun details(a: Activity) = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + a.packageName))

    fun open(a: Activity, what: String): Boolean = when (what) {
        "autostart" -> tryStart(a,
            Intent().setComponent(ComponentName("com.miui.securitycenter", "com.miui.permcenter.autostart.AutoStartManagementActivity")),
            Intent("miui.intent.action.OP_AUTO_START").addCategory(Intent.CATEGORY_DEFAULT),
            details(a))
        "battery" -> tryStart(a,
            Intent().setComponent(ComponentName("com.miui.powerkeeper", "com.miui.powerkeeper.ui.HiddenAppsConfigActivity"))
                .putExtra("package_name", a.packageName).putExtra("package_label", a.getString(R.string.app_name)),
            details(a))
        "exact" -> if (Build.VERSION.SDK_INT >= 31) tryStart(a,
            Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM, Uri.parse("package:" + a.packageName)), details(a)) else true
        "notifications" -> tryStart(a,
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, a.packageName), details(a))
        else -> tryStart(a, details(a))
    }

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("app", Context.MODE_PRIVATE)
    fun cardShown(ctx: Context) = prefs(ctx).getBoolean("xiaomiCard", false)

    /** the Xiaomi card over the page; [force] = opened from the ☰ menu */
    fun showCard(a: Activity, root: FrameLayout, dark: Boolean, force: Boolean = false) {
        if (!force && (cardShown(a) || !isXiaomi())) return
        if (root.findViewWithTag<View>("xiaomi-card") != null) return
        prefs(a).edit().putBoolean("xiaomiCard", true).apply()
        val d = a.resources.displayMetrics.density
        fun dp(v: Int) = (v * d).toInt()
        val paper = Color.parseColor(if (dark) "#1B1F1C" else "#FFFFFF")
        val ink = Color.parseColor(if (dark) "#E8E6E0" else "#1F2421")
        val ink2 = Color.parseColor(if (dark) "#A3A8A1" else "#5F655E")
        val accent = Color.parseColor(if (dark) "#AAC198" else "#4E5F42")

        val scrim = FrameLayout(a).apply {
            tag = "xiaomi-card"
            setBackgroundColor(Color.parseColor("#66000000"))
            isClickable = true
        }
        val card = LinearLayout(a).apply {
            orientation = LinearLayout.VERTICAL
            layoutDirection = View.LAYOUT_DIRECTION_RTL
            setPadding(dp(20), dp(18), dp(20), dp(14))
            background = GradientDrawable().apply { setColor(paper); cornerRadius = dp(24).toFloat() }
            elevation = dp(8).toFloat()
        }
        fun text(s: String, size: Float, color: Int, bold: Boolean = false) = TextView(a).apply {
            text = s; textSize = size; setTextColor(color); textDirection = View.TEXT_DIRECTION_RTL
            gravity = Gravity.START; setLineSpacing(0f, 1.25f)
            if (bold) setTypeface(typeface, Typeface.BOLD)
        }
        card.addView(text("اعلان‌ها روی گوشی شیائومی", 17f, ink, true))
        card.addView(text("شیائومی کارهای پس‌زمینه رو می‌بنده. برای اینکه خبرها، یادآور ددلاین و هشدارها به‌موقع برسن:\n" +
            "1. «اجرای خودکار» (Autostart) رو برای «دستیار خبری» روشن کن.\n" +
            "2. در «صرفه‌جویی باتری» گزینه‌ی «بدون محدودیت» (No restrictions) رو انتخاب کن.", 14f, ink2).apply {
            setPadding(0, dp(8), 0, dp(12))
        })
        fun btn(label: String, filled: Boolean, onClick: () -> Unit) = Button(a).apply {
            text = label; isAllCaps = false; textSize = 14f
            setTextColor(if (filled) paper else accent)
            background = GradientDrawable().apply {
                cornerRadius = dp(22).toFloat()
                if (filled) setColor(accent) else { setColor(Color.TRANSPARENT); setStroke(dp(1), accent) }
            }
            minHeight = dp(44); minimumHeight = dp(44)
            setOnClickListener { onClick() }
        }
        val row = LinearLayout(a).apply { orientation = LinearLayout.HORIZONTAL; layoutDirection = View.LAYOUT_DIRECTION_RTL }
        val lp = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply { marginEnd = dp(8) }
        row.addView(btn("اجرای خودکار", true) { open(a, "autostart") }, lp)
        row.addView(btn("باتری", true) { open(a, "battery") }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        card.addView(row)
        card.addView(btn("انجام شد", false) { root.removeView(scrim) }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(8) })
        card.addView(text("بعداً هم از ☰ › اعلان‌ها پیداش می‌کنی.", 12f, ink2).apply { setPadding(0, dp(8), 0, 0) })
        scrim.addView(card, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM).apply {
            setMargins(dp(12), 0, dp(12), dp(16))
        })
        scrim.setOnClickListener { root.removeView(scrim) }
        card.isClickable = true
        root.addView(scrim, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
    }

    fun closeCard(root: FrameLayout): Boolean {
        val v = root.findViewWithTag<View>("xiaomi-card") ?: return false
        root.removeView(v); return true
    }
}
