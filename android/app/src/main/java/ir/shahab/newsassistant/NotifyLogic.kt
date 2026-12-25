package ir.shahab.newsassistant

import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/**
 * Which notifications to show, from data/notify.json (unit-tested, no Android types).
 * Mirrors the site's web push (push/worker.js):
 *  - new news in the user's active categories: ≤3 → one each (title = category, tap → ?n=<id>),
 *    more → one summary «N خبر تازه در دستیار خبری» with the top 3 categories;
 *  - FPL deadline: once per gameweek, when 0 < time left ≤ 150 min;
 *  - stale news: news older than 3 h, at most every 6 h.
 * The first run after notifications are turned on only records what is there (no flood).
 */
object NotifyLogic {
    const val SITE = "https://shahabsh13.github.io/shahabai-news/"
    const val SEEN_CAP = 600

    data class Item(val id: String, val title: String, val cat: String, val pub: String)
    data class Feed(val generatedMs: Long, val items: List<Item>, val fplGw: Int?, val fplDeadlineMs: Long)
    data class State(val seen: List<String>, val cats: Set<String>, val fplSent: Set<String>, val staleLastMs: Long)
    data class Msg(val channel: String, val title: String, val body: String, val url: String, val tag: String)
    data class Plan(val msgs: List<Msg>, val seen: List<String>, val fplSent: Set<String>, val staleLastMs: Long)

    const val CH_NEWS = "news"
    const val CH_FPL = "fpl"
    const val CH_SYS = "system"

    fun fa(n: Any): String = n.toString().map { c -> if (c in '0'..'9') "۰۱۲۳۴۵۶۷۸۹"[c - '0'] else c }.joinToString("")

    fun tehHM(ms: Long): String {
        val f = SimpleDateFormat("HH:mm", Locale.US)
        f.timeZone = TimeZone.getTimeZone("Asia/Tehran")
        return fa(f.format(java.util.Date(ms)))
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
        // news
        val ids = feed.items.map { it.id }
        val seenSet = st.seen.toHashSet()
        if (st.seen.isNotEmpty()) {
            val fresh = feed.items.filter { it.id !in seenSet }.sortedByDescending { it.pub }
            val mine = fresh.filter { st.cats.isEmpty() || it.cat in st.cats }
            msgs += newsMsgs(mine)
        }
        val seen = LinkedHashSet<String>()
        ids.forEach { seen.add(it) }
        st.seen.forEach { if (seen.size < SEEN_CAP) seen.add(it) }
        // FPL deadline, ~2 h before (once per GW)
        val fplSent = st.fplSent.toMutableSet()
        if (feed.fplDeadlineMs > 0) {
            val left = feed.fplDeadlineMs - nowMs
            val key = "fpl" + (feed.fplGw ?: feed.fplDeadlineMs)
            if (left > 0 && left <= 150 * 60_000L && key !in fplSent) {
                fplSent.add(key)
                val h = left / 3_600_000L
                val m = Math.round((left % 3_600_000L) / 60_000.0)
                val rem = (if (h > 0) fa(h) + " ساعت" else "") + (if (h > 0 && m > 0) " و " else "") + (if (m > 0) fa(m) + " دقیقه" else "")
                msgs += Msg(CH_FPL, "ددلاین فانتزی هفته " + fa(feed.fplGw ?: ""), rem + " مونده، ساعت " + tehHM(feed.fplDeadlineMs) + ". تیم و کاپیتانت رو چک کن.",
                    SITE + "?fpl=1", key)
            }
            // keep the set small: only recent gameweek keys
            while (fplSent.size > 6) fplSent.remove(fplSent.first())
        }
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
        return Plan(msgs, seen.toList(), fplSent, staleLast)
    }
}
