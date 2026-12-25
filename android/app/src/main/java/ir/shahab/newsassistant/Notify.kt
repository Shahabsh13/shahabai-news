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
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

/** Native notifications (Web Push does not work inside a WebView). No FCM: a WorkManager job polls data/notify.json. */
object Notify {
    private const val PREFS = "notify"
    private const val WORK = "notify-poll"
    const val FEED = NotifyLogic.SITE + "data/notify.json"

    private fun p(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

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

    /** turning on starts from what is already published (the first poll records it silently) */
    fun setOn(ctx: Context, on: Boolean) {
        val e = p(ctx).edit().putBoolean("on", on)
        if (on && !isOn(ctx)) e.putString("seen", "[]")
        e.apply()
        schedule(ctx)
    }

    fun setCats(ctx: Context, cats: List<String>) {
        p(ctx).edit().putString("cats", JSONArray(cats.take(40)).toString()).apply()
    }

    fun schedule(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        if (!isOn(ctx)) { wm.cancelUniqueWork(WORK); return }
        val req = PeriodicWorkRequestBuilder<NotifyWorker>(15, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        wm.enqueueUniquePeriodicWork(WORK, ExistingPeriodicWorkPolicy.KEEP, req)
    }

    fun channels(ctx: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_NEWS, "خبرهای تازه", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "خبرهای تازه در دسته‌های فعال تو" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_FPL, "یادآور فانتزی", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "حدود ۲ ساعت قبل از ددلاین هر هفته" })
        nm.createNotificationChannel(NotificationChannel(NotifyLogic.CH_SYS, "وضعیت دستیار خبری", NotificationManager.IMPORTANCE_LOW)
            .apply { description = "وقتی خبرها چند ساعت به‌روز نشده‌اند" })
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

    /** one poll: fetch, decide, post, remember (also used by tests via NotifyLogic) */
    fun poll(ctx: Context): Boolean {
        if (!isOn(ctx)) return true
        val json = httpGet(FEED + "?t=" + (System.currentTimeMillis() / 60_000L)) ?: return false
        val feed = try { parseFeed(JSONObject(json)) } catch (e: Exception) { return false }
        val pr = p(ctx)
        val seen = try { val a = JSONArray(pr.getString("seen", "[]")); (0 until a.length()).map { a.getString(it) } } catch (e: Exception) { emptyList() }
        val st = NotifyLogic.State(seen, cats(ctx), pr.getStringSet("fplSent", emptySet())!!.toSet(), pr.getLong("staleLast", 0L))
        val plan = NotifyLogic.plan(feed, st, System.currentTimeMillis())
        pr.edit()
            .putString("seen", JSONArray(plan.seen).toString())
            .putStringSet("fplSent", HashSet(plan.fplSent))
            .putLong("staleLast", plan.staleLastMs)
            .apply()
        plan.msgs.forEach { post(ctx, it) }
        return true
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
        if (Notify.poll(applicationContext)) Result.success() else Result.retry()
    }
}
