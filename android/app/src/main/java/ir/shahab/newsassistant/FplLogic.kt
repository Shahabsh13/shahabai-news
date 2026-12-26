package ir.shahab.newsassistant

import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/**
 * FPL decisions for 1.0.4 (unit-tested, no Android types):
 *  - deadline reminders 24 h / 2 h / 30 min before each deadline (schedule),
 *  - lineup warnings before the deadline (lineupIssues),
 *  - own-player alerts: status/news and price changes from bootstrap-static, goals / assists /
 *    clean sheets / bonus from event/{gw}/live, each event once (dedupe by key),
 *  - widget figures (current GW, live points, time left).
 * Persian copy, player names in English, English digits.
 */
object FplLogic {
    const val OWNER = 10441329L
    const val MIN = 60_000L
    const val HOUR = 3_600_000L

    data class Event(val id: Int, val deadlineMs: Long, val finished: Boolean = false)
    data class Player(val id: Int, val name: String, val team: Int, val type: Int, val status: String, val chance: Int?, val news: String, val cost: Int)
    data class Fixture(val event: Int?, val home: Int, val away: Int, val kickoffMs: Long, val started: Boolean, val finished: Boolean)
    data class Pick(val el: Int, val pos: Int, val mult: Int, val captain: Boolean, val vice: Boolean)
    data class Transfers(val limit: Int?, val made: Int)
    data class Live(val minutes: Int, val goals: Int, val assists: Int, val cs: Int, val bonus: Int, val points: Int)
    data class Reminder(val gw: Int, val kind: String, val atMs: Long, val deadlineMs: Long)
    data class Alert(val key: String, val type: String, val text: String)
    data class Toggles(val status: Boolean = true, val price: Boolean = true, val live: Boolean = true)

    /** lead times, longest first: kind → ms before the deadline */
    val LEADS = listOf("24h" to 24 * HOUR, "2h" to 2 * HOUR, "30m" to 30 * MIN)

    // ---------- time ----------
    fun tehHM(ms: Long): String {
        val f = SimpleDateFormat("HH:mm", Locale.US); f.timeZone = TimeZone.getTimeZone("Asia/Tehran")
        return f.format(java.util.Date(ms))
    }

    private val WD = arrayOf("یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه")
    /** «شنبه 14:30» (Tehran) */
    fun tehDayHM(ms: Long): String {
        val c = java.util.Calendar.getInstance(TimeZone.getTimeZone("Asia/Tehran"), Locale.US); c.timeInMillis = ms
        return WD[c.get(java.util.Calendar.DAY_OF_WEEK) - 1] + " " + tehHM(ms)
    }

    /** «1 روز و 4 ساعت», «2 ساعت و 5 دقیقه», «30 دقیقه»; minutes only under 3 hours */
    fun leftText(ms: Long): String {
        if (ms <= 0) return "تمام شد"
        val totalMin = (ms + 30_000L) / MIN
        val d = totalMin / (24 * 60); val h = (totalMin % (24 * 60)) / 60; val m = totalMin % 60
        val parts = ArrayList<String>()
        if (d > 0) parts += "$d روز"
        if (h > 0) parts += "$h ساعت"
        if (d == 0L && totalMin < 180 && m > 0) parts += "$m دقیقه"
        if (parts.isEmpty()) parts += "1 دقیقه"
        return parts.take(2).joinToString(" و ")
    }

    // ---------- gameweeks ----------
    fun nextEvent(events: List<Event>, now: Long): Event? = events.filter { it.deadlineMs > now }.minByOrNull { it.deadlineMs }
    /** the GW whose deadline passed last (being played / just played) */
    fun currentEvent(events: List<Event>, now: Long): Event? = events.filter { it.deadlineMs in 1..now }.maxByOrNull { it.deadlineMs }

    /**
     * Alarms to set: for the next [count] deadlines, each lead time still ahead. A lead time missed by at most
     * [graceMs] (phone off, app just installed) fires now, as long as the deadline is still 5+ minutes away.
     */
    fun schedule(events: List<Event>, now: Long, sent: Set<String> = emptySet(), count: Int = 2, graceMs: Long = 20 * MIN): List<Reminder> {
        val out = ArrayList<Reminder>()
        events.filter { it.deadlineMs > now }.sortedBy { it.deadlineMs }.take(count).forEach { e ->
            for ((kind, lead) in LEADS) {
                if (sentKey(e.id, kind) in sent) continue
                val at = e.deadlineMs - lead
                if (at > now) out += Reminder(e.id, kind, at, e.deadlineMs)
                else if (now - at <= graceMs && e.deadlineMs - now >= 5 * MIN) out += Reminder(e.id, kind, now, e.deadlineMs)
            }
        }
        return out.sortedBy { it.atMs }
    }

    fun sentKey(gw: Int, kind: String) = "dl:$gw:$kind"

    fun requestCode(r: Reminder): Int = r.gw * 10 + LEADS.indexOfFirst { it.first == r.kind }.coerceAtLeast(0)

    fun deadlineTitle(gw: Int) = "ددلاین فانتزی هفته $gw"
    fun deadlineBody(deadlineMs: Long, now: Long): String =
        leftText(deadlineMs - now) + " مونده · " + tehDayHM(deadlineMs) + ". تیم و کاپیتانت رو چک کن."

    // ---------- lineup warnings ----------
    fun statusFa(p: Player): String {
        val base = when (p.status) {
            "i" -> "مصدوم"; "d" -> "مشکوک"; "s" -> "محروم"; "u" -> "غایب"; "n" -> "غایب"; else -> ""
        }
        val ch = p.chance
        return when {
            ch != null && ch in 1..99 && base.isNotEmpty() -> "$base $ch%"
            ch != null && ch in 1..99 -> "$ch%"
            else -> base
        }
    }

    fun isDoubt(p: Player): Boolean = p.status != "a" || (p.chance != null && p.chance < 75)

    fun teamsPlaying(fixtures: List<Fixture>, gw: Int): Set<Int> =
        fixtures.filter { it.event == gw }.flatMap { listOf(it.home, it.away) }.toSet()

    /**
     * Issues in the starting XI for [gw]. [fixtures] = null when unknown (no blank check).
     * Empty list = nothing to warn about.
     */
    fun lineupIssues(picks: List<Pick>, players: Map<Int, Player>, fixtures: List<Fixture>?, gw: Int, transfers: Transfers?): List<String> {
        val out = ArrayList<String>()
        val playing = fixtures?.let { teamsPlaying(it, gw) }
        fun blank(p: Player) = playing != null && playing.isNotEmpty() && p.team !in playing
        val xi = picks.filter { it.pos in 1..11 }
        val cap = picks.firstOrNull { it.captain }
        val vice = picks.firstOrNull { it.vice }
        fun capLine(label: String, pk: Pick?) {
            val p = pk?.let { players[it.el] } ?: return
            if (blank(p)) out += "$label ${p.name}: این هفته بازی نداره"
            else if (isDoubt(p)) out += "$label ${p.name}: ${statusFa(p)}"
        }
        capLine("کاپیتان", cap)
        capLine("کمک‌کاپیتان", vice)
        val others = xi.filter { !it.captain && !it.vice }.mapNotNull { players[it.el] }
        val inj = others.filter { !blank(it) && isDoubt(it) }
        if (inj.isNotEmpty()) out += "در ترکیب: " + inj.joinToString("، ") { it.name + " (" + statusFa(it) + ")" }
        val bl = others.filter { blank(it) }
        if (bl.isNotEmpty()) out += "بدون بازی در ترکیب: " + bl.joinToString("، ") { it.name }
        val free = transfers?.limit?.let { it - transfers.made } ?: 0
        if (free > 0) out += "$free انتقال رایگان استفاده نشده"
        return out
    }

    fun lineupTitle(gw: Int, deadlineMs: Long, now: Long) = "هشدار ترکیب هفته $gw · " + leftText(deadlineMs - now) + " تا ددلاین"

    // ---------- own-player alerts ----------
    data class Snap(val status: String, val chance: Int?, val news: String, val cost: Int)

    fun snapOf(p: Player) = Snap(p.status, p.chance, p.news, p.cost)

    private fun price(c: Int) = String.format(Locale.US, "%.1f", c / 10.0)

    /** status/news and price changes for squad players; no baseline (prev missing) → nothing */
    fun playerChanges(prev: Map<Int, Snap>, cur: Map<Int, Player>, squad: Set<Int>, t: Toggles): List<Alert> {
        val out = ArrayList<Alert>()
        for (id in squad) {
            val p = cur[id] ?: continue
            val s = prev[id] ?: continue
            if (t.status && (s.status != p.status || s.news.trim() != p.news.trim())) {
                val txt = if (p.status == "a" && p.news.isBlank()) "${p.name}: دوباره آماده ✅"
                else "${p.name}: " + statusFa(p).ifBlank { "خبر تازه" } + (if (p.news.isNotBlank()) " — " + p.news.trim() else "")
                out += Alert("st:$id:${p.status}:${p.chance ?: -1}:${p.news.trim().hashCode()}", "status", txt)
            }
            if (t.price && s.cost != p.cost) {
                val up = p.cost > s.cost
                out += Alert("pr:$id:${p.cost}", "price", "${p.name} " + (if (up) "↑" else "↓") + " " + price(p.cost) + (if (up) " (گرون شد)" else " (ارزون شد)"))
            }
        }
        return out
    }

    /**
     * Goals, assists, bonus (as soon as they show in live data) and clean sheets (only once the team's match
     * is finished, GK/DEF/MID) for squad players. Keys carry the count, so the 2nd goal is a new event.
     */
    fun liveAlerts(gw: Int, live: Map<Int, Live>, squad: Set<Int>, players: Map<Int, Player>, finishedTeams: Set<Int>, t: Toggles): List<Alert> {
        if (!t.live) return emptyList()
        val out = ArrayList<Alert>()
        for (id in squad) {
            val l = live[id] ?: continue
            val p = players[id] ?: continue
            for (k in 1..l.goals) out += Alert("g:$gw:$id:$k", "live", "⚽ گل ${p.name}" + if (k > 1) " (گل $k)" else "")
            for (k in 1..l.assists) out += Alert("a:$gw:$id:$k", "live", "🅰️ پاس گل ${p.name}" + if (k > 1) " ($k)" else "")
            if (l.cs > 0 && p.type in 1..3 && p.team in finishedTeams) out += Alert("cs:$gw:$id", "live", "🧤 کلین‌شیت ${p.name}")
            if (l.bonus > 0) out += Alert("b:$gw:$id:${l.bonus}", "live", "⭐ ${l.bonus} بونوس ${p.name}")
        }
        return out
    }

    /** keeps only alerts not sent before; returns them and the updated key list (newest last, capped) */
    fun dedupe(alerts: List<Alert>, sent: List<String>, cap: Int = 800): Pair<List<Alert>, List<String>> {
        val seen = sent.toHashSet()
        val fresh = ArrayList<Alert>()
        for (a in alerts) if (seen.add(a.key)) fresh += a
        val keys = (sent + fresh.map { it.key })
        return fresh to (if (keys.size > cap) keys.takeLast(cap) else keys)
    }

    /** ≤3 alerts → one each; more → one summary */
    fun alertMsgs(alerts: List<Alert>): List<Pair<String, String>> {
        if (alerts.isEmpty()) return emptyList()
        fun title(a: Alert) = when (a.type) { "price" -> "قیمت بازیکنت"; "live" -> "بازیکنت در بازی"; else -> "خبر بازیکنت" }
        if (alerts.size <= 3) return alerts.map { title(it) to it.text }
        return listOf("${alerts.size} خبر از بازیکن‌هات" to alerts.joinToString("\n") { it.text })
    }

    // ---------- live window / points ----------
    /** a match of [gw] is on or ended within the last 3 h (bonus, clean sheets still arriving) */
    fun liveWindow(fixtures: List<Fixture>, gw: Int, now: Long): Boolean =
        fixtures.any { it.event == gw && it.kickoffMs > 0 && it.kickoffMs <= now && (!it.finished || now - it.kickoffMs <= 5 * HOUR) }

    fun finishedTeams(fixtures: List<Fixture>, gw: Int): Set<Int> =
        fixtures.filter { it.event == gw && it.finished }.flatMap { listOf(it.home, it.away) }.toSet()

    fun livePoints(picks: List<Pick>, live: Map<Int, Live>): Int = picks.sumOf { (live[it.el]?.points ?: 0) * it.mult }
}
