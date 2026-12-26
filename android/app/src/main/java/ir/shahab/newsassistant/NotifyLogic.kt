package ir.shahab.newsassistant

import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/**
 * Which news notifications to show, from data/notify.json (unit-tested, no Android types).
 * Mirrors the site's web push (push/worker.js):
 *  - new news in the user's active categories: ≤3 → one each (title = category, tap → ?n=<id>),
 *    more → one summary «N خبر تازه در دستیار خبری» with the top 3 categories;
 *  - stale news: news older than 3 h, at most every 6 h.
 * The first check after notifications are turned on shows only the newest 1–3 items of the last 30 minutes
 * (no flood, but not silent). FPL deadline reminders are local alarms since 1.0.4 (Deadlines / FplLogic).
 * English digits (1.0.4).
 */
object NotifyLogic {
    const val SITE = "https://shahabsh13.github.io/shahabai-news/"
    const val SEEN_CAP = 600
    const val FIRST_WINDOW_MS = 30 * 60_000L

    data class Item(val id: String, val title: String, val cat: String, val pub: String)
    data class Feed(val generatedMs: Long, val items: List<Item>, val fplGw: Int?, val fplDeadlineMs: Long)
    data class State(val seen: List<String>, val cats: Set<String>, val staleLastMs: Long)
    data class Msg(val channel: String, val title: String, val body: String, val url: String, val tag: String)
    data class Plan(val msgs: List<Msg>, val seen: List<String>, val staleLastMs: Long, val newsCount: Int)

    const val CH_NEWS = "news"
    const val CH_DEADLINE = "deadline"
    const val CH_LINEUP = "lineup"
    const val CH_PLAYERS = "players"
    const val CH_SYS = "system"

    /** digits as they are (English) — kept as a function so copy stays in one style */
    fun fa(n: Any): String = n.toString()

    fun tehHM(ms: Long): String {
        val f = SimpleDateFormat("HH:mm", Locale.US)
        f.timeZone = TimeZone.getTimeZone("Asia/Tehran")
        return f.format(java.util.Date(ms))
    }

    /** ISO 8601 (Z, ±hh:mm, optional fraction) → epoch ms; 0 when unreadable */
    fun parseIso(s: String?): Long {
        if (s.isNullOrBlank()) return 0L
        var t = s.trim().replace(Regex("\\.\\d+"), "")
        if (t.endsWith("Z")) t = t.dropLast(1) + "+00:00"
        if (Regex(".*T\\d\\d:\\d\\d[+-].*").matches(t)) t = t.replaceFirst(Regex("(T\\d\\d:\\d\\d)"), "$1:00")
        if (!Regex(".*[+-]\\d\\d:\\d\\d$").matches(t)) t += "+00:00"
        return try {
            val f = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.US)
            f.isLenient = false
            f.parse(t)?.time ?: 0L
        } catch (e: Exception) { 0L }
    }

    fun newsMsgs(items: List<Item>): List<Msg> {
        if (items.isEmpty()) return emptyList()
        if (items.size <= 3) return items.map {
            Msg(CH_NEWS, it.cat.ifBlank { "دستیار خبری" }, it.title, SITE + "?n=" + it.id, it.id)
        }
        val byc = LinkedHashMap<String, Int>()
        items.forEach { byc[it.cat] = (byc[it.cat] ?: 0) + 1 }
        val top = byc.entries.sortedByDescending { it.value }.take(3).joinToString("، ") { it.key + " " + fa(it.value) }
        return listOf(Msg(CH_NEWS, fa(items.size) + " خبر تازه در دستیار خبری", items[0].title + "\n" + top, SITE, "batch"))
    }

    fun plan(feed: Feed, st: State, nowMs: Long): Plan {
        val msgs = ArrayList<Msg>()
        val seenSet = st.seen.toHashSet()
        val mine: List<Item> = if (st.seen.isNotEmpty()) {
            feed.items.filter { it.id !in seenSet }.sortedByDescending { it.pub }
                .filter { st.cats.isEmpty() || it.cat in st.cats }
        } else {
            // first check: newest 1–3 of the last 30 minutes
            feed.items.filter { val t = parseIso(it.pub); t > 0 && nowMs - t <= FIRST_WINDOW_MS && t <= nowMs + 5 * 60_000L }
                .filter { st.cats.isEmpty() || it.cat in st.cats }
                .sortedByDescending { parseIso(it.pub) }.take(3)
        }
        msgs += newsMsgs(mine)
        val seen = LinkedHashSet<String>()
        feed.items.forEach { seen.add(it.id) }
        st.seen.forEach { if (seen.size < SEEN_CAP) seen.add(it) }
        // stale news
        var staleLast = st.staleLastMs
        if (feed.generatedMs > 0) {
            val age = nowMs - feed.generatedMs
            if (age < 3 * 3_600_000L) staleLast = 0L
            else if (nowMs - staleLast >= 6 * 3_600_000L) {
                staleLast = nowMs
                msgs += Msg(CH_SYS, "خبرها آپدیت نشده", fa(age / 3_600_000L) + " ساعته خبر تازه‌ای جمع نشده. آخرین آپدیت: ساعت " + tehHM(feed.generatedMs), SITE, "stale")
            }
        }
        return Plan(msgs, seen.toList(), staleLast, mine.size)
    }
}
