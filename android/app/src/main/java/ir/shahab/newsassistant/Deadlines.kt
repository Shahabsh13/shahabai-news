package ir.shahab.newsassistant

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray

/**
 * FPL deadline reminders as local alarms (work offline once the deadlines are cached): 24 h, 2 h and 30 min
 * before the next two deadlines. Exact when Android allows it (12+: «Alarms & reminders» permission), else
 * inexact (allow-while-idle, may come a few minutes late). Rescheduled on boot, app update, permission change,
 * fresh deadlines and after each alarm.
 */
object Deadlines {
    const val ACTION = "ir.shahab.newsassistant.DEADLINE"
    private fun p(ctx: Context) = ctx.getSharedPreferences("deadlines", Context.MODE_PRIVATE)

    fun exactAllowed(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT < 31) return true
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return false
        return try { am.canScheduleExactAlarms() } catch (e: Exception) { false }
    }

    fun sent(ctx: Context): Set<String> = try {
        val a = JSONArray(p(ctx).getString("sent", "[]")); (0 until a.length()).map { a.getString(it) }.toSet()
    } catch (e: Exception) { emptySet() }

    /** marks a reminder as handled; false if it already was */
    fun markSent(ctx: Context, key: String): Boolean {
        val cur = try { val a = JSONArray(p(ctx).getString("sent", "[]")); (0 until a.length()).map { a.getString(it) } } catch (e: Exception) { emptyList() }
        if (key in cur) return false
        p(ctx).edit().putString("sent", JSONArray((cur + key).takeLast(30)).toString()).apply()
        return true
    }

    private fun pi(ctx: Context, code: Int, r: FplLogic.Reminder?): PendingIntent {
        val i = Intent(ctx, DeadlineReceiver::class.java).setAction(ACTION)
        if (r != null) i.putExtra("gw", r.gw).putExtra("kind", r.kind).putExtra("dl", r.deadlineMs)
        return PendingIntent.getBroadcast(ctx, code, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    @Synchronized
    fun reschedule(ctx: Context) {
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return
        val pr = p(ctx)
        // cancel what was set before
        try {
            val old = JSONArray(pr.getString("codes", "[]"))
            for (k in 0 until old.length()) am.cancel(pi(ctx, old.getInt(k), null))
        } catch (e: Exception) {}
        val on = Notify.isOn(ctx) && (Notify.alert(ctx, "deadline") || Notify.alert(ctx, "lineup"))
        val list = if (on) FplLogic.schedule(FplData.events(ctx), System.currentTimeMillis(), sent(ctx)) else emptyList()
        val exact = exactAllowed(ctx)
        val codes = JSONArray()
        for (r in list) {
            val code = FplLogic.requestCode(r)
            val intent = pi(ctx, code, r)
            try {
                if (exact) am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.atMs, intent)
                else am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.atMs, intent)
                codes.put(code)
            } catch (e: SecurityException) {
                try { am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.atMs, intent); codes.put(code) } catch (x: Exception) {}
            }
        }
        pr.edit().putString("codes", codes.toString()).putBoolean("exact", exact).apply()
    }
}

class DeadlineReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action == Deadlines.ACTION) {
            val gw = intent.getIntExtra("gw", -1); val kind = intent.getStringExtra("kind") ?: return
            if (gw < 0) return
            val req = OneTimeWorkRequestBuilder<DeadlineWorker>()
                .setInputData(workDataOf("gw" to gw, "kind" to kind, "dl" to intent.getLongExtra("dl", 0L)))
                .build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("deadline-$gw-$kind", ExistingWorkPolicy.KEEP, req)
        }
    }
}

/** BOOT_COMPLETED, MY_PACKAGE_REPLACED, exact-alarm permission changed, time / time zone set: set the alarms again */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        try { Deadlines.reschedule(ctx) } catch (e: Exception) {}
        try { Notify.schedule(ctx) } catch (e: Exception) {}
        try { Widget.update(ctx) } catch (e: Exception) {}
    }
}

/** posts the reminder, then (2 h / 30 min) the lineup warnings if there are any; works offline from cached data */
class DeadlineWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val c = applicationContext
        val gw = inputData.getInt("gw", -1); val kind = inputData.getString("kind") ?: ""
        val now = System.currentTimeMillis()
        val dl = FplData.events(c).firstOrNull { it.id == gw }?.deadlineMs ?: inputData.getLong("dl", 0L)
        if (gw > 0 && dl > now && Notify.isOn(c) && Deadlines.markSent(c, FplLogic.sentKey(gw, kind))) {
            if (Notify.alert(c, "deadline")) {
                Notify.post(c, NotifyLogic.Msg(NotifyLogic.CH_DEADLINE, FplLogic.deadlineTitle(gw), FplLogic.deadlineBody(dl, now),
                    NotifyLogic.SITE + "?fpl=1", "deadline-$gw"))
            }
            if ((kind == "2h" || kind == "30m") && Notify.alert(c, "lineup")) {
                try { lineup(c, gw, dl) } catch (e: Exception) {}
            }
        }
        try { Deadlines.reschedule(c) } catch (e: Exception) {}
        try { Widget.update(c) } catch (e: Exception) {}
        Result.success()
    }

    private fun lineup(c: Context, gw: Int, dl: Long) {
        FplData.refreshBootstrap(c, force = true)
        val team = FplData.teamNow(c) ?: return
        if (team.picks.isEmpty()) return
        val fx = FplData.fixtures(c, gw, 6 * FplLogic.HOUR)
        // a squad synced before the last deadline: picks still useful, its transfer counts are not
        val prevDl = FplLogic.currentEvent(FplData.events(c), System.currentTimeMillis())?.deadlineMs ?: 0L
        val issues = FplLogic.lineupIssues(team.picks, FplData.players(c), fx, gw, if (team.at >= prevDl) team.transfers else null)
        if (issues.isEmpty()) return
        val now = System.currentTimeMillis()
        Notify.post(c, NotifyLogic.Msg(NotifyLogic.CH_LINEUP, FplLogic.lineupTitle(gw, dl, now), issues.joinToString("\n"),
            NotifyLogic.SITE + "?fpl=1", "lineup-$gw"))
    }
}
