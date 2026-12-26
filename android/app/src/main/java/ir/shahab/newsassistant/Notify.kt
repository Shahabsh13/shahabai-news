package ir.shahab.newsassistant

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

/**
 * Native notifications (Web Push does not work inside a WebView). No FCM: a WorkManager job (every 15 min, the
 * Android minimum) polls data/notify.json and FPL; 1.0.4 adds an immediate check on start / return to the app /
 * enabling, deadline alarms (Deadlines), lineup warnings, own-player alerts and the home-screen widget.
 */
object Notify {
    private const val PREFS = "notify"
    private const val WORK = "notify-poll"
    private const val WORK_NOW = "notify-now"
    const val FEED = NotifyLogic.SITE + "data/notify.json"
    const val KEY_LAST = "last"

    fun p(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun isOn(ctx: Context) = p(ctx).getBoolean("on", false)
    fun cats(ctx: Context): Set<String> = try {
        val a = JSONArray(p(ctx).getString("cats", "[]")); (0 until a.length()).map { a.getString(it) }.toSet()
    } catch (e: Exception) { emptySet() }

    fun hasPermission(ctx: Context): Boolean =
        Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun permState(ctx: Context): String = when {
        !hasPermission(ctx) -> "denied"
        !NotificationManagerCompat.from(ctx).areNotificationsEnabled() -> "blocked"
        else -> "granted"
    }

    // ---------- alert types (toggles in the site's ☰ menu) ----------
    val ALERTS = listOf("deadline", "lineup", "pStatus", "pPrice", "pLive")
    fun alert(ctx: Context, k: String) = p(ctx).getBoolean("a_$k", true)
    fun alertsJson(ctx: Context): JSONObject = JSONObject().also { o -> ALERTS.forEach { o.put(it, alert(ctx, it)) } }
    fun setAlerts(ctx: Context, o: JSONObject) {
        val e = p(ctx).edit(); ALERTS.forEach { if (o.has(it)) e.putBoolean("a_$it", o.optBoolean(it)) }; e.apply()
        Deadlines.reschedule(ctx)
    }
    fun toggles(ctx: Context) = FplLogic.Toggles(alert(ctx, "pStatus"), alert(ctx, "pPrice"), alert(ctx, "pLive"))

    /** turning on starts fresh: the first check shows only the newest 1–3 items of the last 30 minutes */
    fun setOn(ctx: Context, on: Boolean) {
        val e = p(ctx).edit().putBoolean("on", on)
        if (on && !isOn(ctx)) e.putString("seen", "[]")
        e.apply()
        schedule(ctx)
        Deadlines.reschedule(ctx)
        if (on) checkNow(ctx, true)
    }

    fun setCats(ctx: Context, cats: List<String>) {
        p(ctx).edit().putString("cats", JSONArray(cats.take(40)).toString()).apply()
    }

    /** the 15-min job runs while notifications are on or a widget is on the home screen */
    fun schedule(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        if (!isOn(ctx) && !Widget.has(ctx)) { wm.cancelUniqueWork(WORK); return }
        val req = PeriodicWorkRequestBuilder<NotifyWorker>(15, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        wm.enqueueUniquePeriodicWork(WORK, ExistingPeriodicWorkPolicy.UPDATE, req)
    }

    /** one check now (app start, back in the foreground, right after enabling); at most every 2 min unless [force] */
    fun checkNow(ctx: Context, force: Boolean = false) {
        val pr = p(ctx); val now = System.currentTimeMillis()
        if (!force && now - pr.getLong("nowAt", 0L) in 0 until 2 * 60_000L) return
        pr.edit().putLong("nowAt", now).apply()
        val req = OneTimeWorkRequestBuilder<NotifyWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setInputData(workDataOf("now" to true))
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork(WORK_NOW, ExistingWorkPolicy.REPLACE, req)
    }

    fun channels(ctx: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_NEWS, "خبرهای تازه", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "خبرهای تازه در دسته‌های فعال تو" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_DEADLINE, "ددلاین فانتزی", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "24 ساعت، 2 ساعت و 30 دقیقه قبل از ددلاین هر هفته" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_LINEUP, "هشدار ترکیب", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "مصدوم یا بدون بازی در ترکیب، کاپیتان، انتقال رایگان؛ 2 ساعت و 30 دقیقه قبل از ددلاین" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_PLAYERS, "بازیکنان من", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "مصدومیت، تغییر قیمت، گل، پاس گل، کلین‌شیت و بونوس بازیکنان تیمت" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_SYS, "وضعیت دستیار خبری", NotificationManager.IMPORTANCE_LOW)
            .apply { description = "وقتی خبرها چند ساعت به‌روز نشده‌اند" })
        try { nm.deleteNotificationChannel("fpl") } catch (e: Exception) {}   // 1.0.3 deadline channel, replaced by "deadline"
    }

    fun post(ctx: Context, m: NotifyLogic.Msg) {
        if (!hasPermission(ctx)) return
        channels(ctx)
        val i = Intent(ctx, MainActivity::class.java)
            .setAction(Intent.ACTION_VIEW)
            .putExtra(MainActivity.EXTRA_URL, m.url)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val id = m.tag.hashCode()
        val pi = PendingIntent.getActivity(ctx, id, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(ctx, m.channel)
            .setSmallIcon(R.drawable.ic_stat_news)
            .setColor(Color.parseColor("#4E5F42"))
            .setContentTitle(m.title)
            .setContentText(m.body.substringBefore("\n"))
            .setStyle(NotificationCompat.BigTextStyle().bigText(m.body))
            .setContentIntent(pi)
            .setAutoCancel(true)
            .build()
        try { NotificationManagerCompat.from(ctx).notify(m.tag, id, n) } catch (e: SecurityException) {}
    }

    // ---------- last check (shown in the site's ☰ menu) ----------
    fun lastJson(ctx: Context): JSONObject? = try { p(ctx).getString(KEY_LAST, null)?.let { JSONObject(it) } } catch (e: Exception) { null }
    private fun saveLast(ctx: Context, ok: Boolean, n: Int, err: String?) {
        val o = JSONObject().put("at", System.currentTimeMillis()).put("ok", ok).put("n", n)
        if (err != null) o.put("err", err)
        p(ctx).edit().putString(KEY_LAST, o.toString()).apply()
    }

    /** news part: fetch the feed (also for the widget's headline), decide, post, remember. Returns false on a network error */
    fun poll(ctx: Context): Boolean {
        val json = httpGet(FEED + "?t=" + (System.currentTimeMillis() / 60_000L))
        if (json == null) { saveLast(ctx, false, 0, "network"); return false }
        val feed = try { parseFeed(JSONObject(json)) } catch (e: Exception) { saveLast(ctx, false, 0, "data"); return false }
        Widget.saveHeadline(ctx, feed.items.maxByOrNull { NotifyLogic.parseIso(it.pub) })
        if (FplData.mergeFeedDeadline(ctx, feed.fplGw, feed.fplDeadlineMs)) Deadlines.reschedule(ctx)
        if (!isOn(ctx)) { saveLast(ctx, true, 0, null); return true }
        val pr = p(ctx)
        val seen = try { val a = JSONArray(pr.getString("seen", "[]")); (0 until a.length()).map { a.getString(it) } } catch (e: Exception) { emptyList() }
        val st = NotifyLogic.State(seen, cats(ctx), pr.getLong("staleLast", 0L))
        val plan = NotifyLogic.plan(feed, st, System.currentTimeMillis())
        pr.edit()
            .putString("seen", JSONArray(plan.seen).toString())
            .putLong("staleLast", plan.staleLastMs)
            .apply()
        plan.msgs.forEach { post(ctx, it) }
        saveLast(ctx, true, plan.newsCount, null)
        return true
    }

    /** FPL part: player table (status/price alerts), live match alerts, widget points */
    fun fplTick(ctx: Context) {
        val now = System.currentTimeMillis()
        val on = isOn(ctx)
        val t = toggles(ctx)
        val wantPlayers = on && (t.status || t.price || t.live)
        if (!wantPlayers && !Widget.has(ctx)) return
        // the very first run only records what already happened (no burst of old goals right after installing)
        val firstRun = FplData.sentKeys(ctx).isEmpty()
        if (firstRun) FplData.saveSent(ctx, listOf("init"))
        val upd = FplData.refreshBootstrap(ctx)
        if (upd != null) Deadlines.reschedule(ctx)
        val alerts = ArrayList<FplLogic.Alert>()
        val squad = if (wantPlayers) FplData.squad(ctx) else emptySet()
        if (upd != null && wantPlayers && squad.isNotEmpty()) {
            alerts += FplLogic.playerChanges(upd.first.mapValues { FplLogic.snapOf(it.value) }, upd.second, squad, t)
        }
        val cur = FplLogic.currentEvent(FplData.events(ctx), now)
        if (cur != null) {
            val fx0 = FplData.fixtures(ctx, cur.id, 6 * FplLogic.HOUR)
            val inWindow = fx0 != null && FplLogic.liveWindow(fx0, cur.id, now)
            val fx = if (inWindow) FplData.fixtures(ctx, cur.id, 10 * FplLogic.MIN) ?: fx0 else fx0
            val liveAge = now - FplData.liveAt(ctx, cur.id)
            val fetchLive = inWindow || (!cur.finished && liveAge > 3 * FplLogic.HOUR && fx != null && fx.any { it.event == cur.id && it.started })
                || FplData.liveAt(ctx, cur.id) == 0L
            val live = FplData.live(ctx, cur.id, fetchLive)
            if (live != null) {
                if (inWindow && wantPlayers && squad.isNotEmpty() && fx != null) {
                    alerts += FplLogic.liveAlerts(cur.id, live, squad, FplData.players(ctx), FplLogic.finishedTeams(fx, cur.id), t)
                }
                if (Widget.has(ctx)) FplData.publicPicks(ctx, FplData.entryId(ctx), cur.id)?.let { FplData.savePoints(ctx, cur.id, FplLogic.livePoints(it, live)) }
            }
        }
        if (alerts.isNotEmpty()) {
            val sent = FplData.sentKeys(ctx)
            val (fresh, keys) = FplLogic.dedupe(alerts, sent)
            FplData.saveSent(ctx, keys)
            if (on && !firstRun) FplLogic.alertMsgs(fresh).forEachIndexed { i, (title, body) ->
                post(ctx, NotifyLogic.Msg(NotifyLogic.CH_PLAYERS, title, body, NotifyLogic.SITE + "?fpl=1", "pl:" + (fresh.getOrNull(i)?.key ?: "sum$now")))
            }
        }
    }

    fun parseFeed(o: JSONObject): NotifyLogic.Feed {
        val a = o.optJSONArray("items") ?: JSONArray()
        val items = (0 until a.length()).mapNotNull { k ->
            val x = a.optJSONObject(k) ?: return@mapNotNull null
            val id = x.optString("id"); if (id.isBlank()) null
            else NotifyLogic.Item(id, x.optString("t"), x.optString("c"), x.optString("p"))
        }
        val f = o.optJSONObject("fpl")
        val gw = if (f != null && f.has("next_gw") && !f.isNull("next_gw")) f.optInt("next_gw") else null
        return NotifyLogic.Feed(NotifyLogic.parseIso(o.optString("generated_at")), items, gw, NotifyLogic.parseIso(f?.optString("deadline")))
    }

    fun httpGet(u: String, headers: Map<String, String> = emptyMap()): String? = try {
        val c = URL(u).openConnection() as HttpURLConnection
        c.connectTimeout = 15000; c.readTimeout = 20000
        c.setRequestProperty("Accept", "application/json")
        headers.forEach { (k, v) -> c.setRequestProperty(k, v) }
        if (c.responseCode in 200..299) c.inputStream.bufferedReader().use { it.readText() } else null
    } catch (e: Exception) { null }
}

class NotifyWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val c = applicationContext
        val ok = try { Notify.poll(c) } catch (e: Exception) { false }
        try { Notify.fplTick(c) } catch (e: Exception) {}
        try { Widget.update(c) } catch (e: Exception) {}
        if (ok || inputData.getBoolean("now", false)) Result.success() else Result.retry()
    }
}
