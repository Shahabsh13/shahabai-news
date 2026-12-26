package ir.shahab.newsassistant

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

/**
 * Home-screen widget (1.0.4): next FPL deadline + time left, current GW live points (synced entry, else the
 * owner), top news headline. Drawn from cached data (works offline); refreshed by the 15-min job, on app open
 * and by the deadline alarms. Tap opens the app.
 */
object Widget {
    private fun p(ctx: Context) = ctx.getSharedPreferences("widget", Context.MODE_PRIVATE)

    fun ids(ctx: Context): IntArray = try {
        AppWidgetManager.getInstance(ctx).getAppWidgetIds(ComponentName(ctx, NewsWidget::class.java))
    } catch (e: Exception) { IntArray(0) }

    fun has(ctx: Context) = ids(ctx).isNotEmpty()

    fun saveHeadline(ctx: Context, it: NotifyLogic.Item?) {
        if (it == null) return
        p(ctx).edit().putString("news", it.title).putString("newsId", it.id).putLong("newsAt", System.currentTimeMillis()).apply()
    }

    fun update(ctx: Context) {
        val ids = ids(ctx); if (ids.isEmpty()) return
        val now = System.currentTimeMillis()
        val v = RemoteViews(ctx.packageName, R.layout.widget_news)
        val ev = FplData.events(ctx)
        val nx = FplLogic.nextEvent(ev, now)
        if (nx != null) {
            v.setTextViewText(R.id.w_gw, "ددلاین هفته ${nx.id}")
            v.setTextViewText(R.id.w_left, FplLogic.leftText(nx.deadlineMs - now))
            v.setTextViewText(R.id.w_deadline, FplLogic.tehDayHM(nx.deadlineMs))
        } else {
            v.setTextViewText(R.id.w_gw, "ددلاین فانتزی")
            v.setTextViewText(R.id.w_left, "—")
            v.setTextViewText(R.id.w_deadline, "برای گرفتن ددلاین، اپ رو یک بار با اینترنت باز کن")
        }
        val pts = FplData.points(ctx)
        val cur = FplLogic.currentEvent(ev, now)
        if (pts != null && (cur == null || pts.first == cur.id)) {
            v.setTextViewText(R.id.w_ptsl, "امتیاز زنده هفته ${pts.first}")
            v.setTextViewText(R.id.w_pts, pts.second.toString())
        } else {
            v.setTextViewText(R.id.w_ptsl, if (cur != null) "امتیاز زنده هفته ${cur.id}" else "امتیاز زنده")
            v.setTextViewText(R.id.w_pts, "—")
        }
        val pr = p(ctx)
        val news = pr.getString("news", null)
        v.setTextViewText(R.id.w_news, news ?: "خبرها بعد از اولین به‌روزرسانی اینجا میان")
        val at = maxOf(pr.getLong("newsAt", 0L), FplData.playersAt(ctx), pts?.third ?: 0L)
        v.setTextViewText(R.id.w_upd, if (at > 0) "به‌روزرسانی " + FplLogic.tehHM(at) else "")
        val url = pr.getString("newsId", null)?.let { NotifyLogic.SITE + "?n=" + it }
        v.setOnClickPendingIntent(R.id.w_root, open(ctx, NotifyLogic.SITE, 7001))
        v.setOnClickPendingIntent(R.id.w_news, open(ctx, url ?: NotifyLogic.SITE, 7002))
        v.setOnClickPendingIntent(R.id.w_pts, open(ctx, NotifyLogic.SITE + "?fpl=1", 7003))
        v.setOnClickPendingIntent(R.id.w_ptsl, open(ctx, NotifyLogic.SITE + "?fpl=1", 7003))
        try { AppWidgetManager.getInstance(ctx).updateAppWidget(ids, v) } catch (e: Exception) {}
    }

    private fun open(ctx: Context, url: String, code: Int): PendingIntent {
        val i = Intent(ctx, MainActivity::class.java).setAction(Intent.ACTION_VIEW + ".w$code")
            .putExtra(MainActivity.EXTRA_URL, url)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        return PendingIntent.getActivity(ctx, code, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }
}

class NewsWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, mgr: AppWidgetManager, ids: IntArray) {
        Widget.update(ctx)
        Notify.schedule(ctx)
        Notify.checkNow(ctx)
    }
    override fun onEnabled(ctx: Context) { Notify.schedule(ctx); Notify.checkNow(ctx, true) }
    override fun onDisabled(ctx: Context) { Notify.schedule(ctx) }
}
