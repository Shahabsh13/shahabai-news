package ir.shahab.newsassistant

import ir.shahab.newsassistant.NotifyLogic.Feed
import ir.shahab.newsassistant.NotifyLogic.Item
import ir.shahab.newsassistant.NotifyLogic.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class NotifyLogicTest {
    private val now = NotifyLogic.parseIso("2026-12-26T09:00:00Z")
    private fun item(id: String, cat: String = "فوتبال جهان", min: Int = 0) =
        Item(id, "عنوان $id", cat, "2026-12-26T08:%02d:00Z".format(min))
    private fun feed(items: List<Item>, gen: Long = now - 10 * 60_000L, gw: Int? = null, dl: Long = 0L) = Feed(gen, items, gw, dl)
    private fun st(seen: List<String> = emptyList(), cats: Set<String> = emptySet(), fpl: Set<String> = emptySet(), stale: Long = 0L) = State(seen, cats, fpl, stale)

    @Test fun parseIsoFormats() {
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00:00Z"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T14:30:00+03:30"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00:00.123456+00:00"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00Z"))
        assertEquals(0L, NotifyLogic.parseIso("nope"))
        assertEquals(0L, NotifyLogic.parseIso(null))
    }

    @Test fun firstRunIsSilentAndRecordsEverything() {
        val p = NotifyLogic.plan(feed(listOf(item("a"), item("b"))), st(), now)
        assertTrue(p.msgs.isEmpty())
        assertEquals(listOf("a", "b"), p.seen)
    }

    @Test fun upToThreeNewItemsOneEachNewestFirst() {
        val f = feed(listOf(item("old"), item("n1", "مالیات و حسابداری", 5), item("n2", min = 9)))
        val p = NotifyLogic.plan(f, st(seen = listOf("old")), now)
        assertEquals(2, p.msgs.size)
        assertEquals("n2", p.msgs[0].tag)
        assertEquals("فوتبال جهان", p.msgs[0].title)
        assertEquals("عنوان n2", p.msgs[0].body)
        assertEquals(NotifyLogic.SITE + "?n=n2", p.msgs[0].url)
        assertEquals(NotifyLogic.CH_NEWS, p.msgs[1].channel)
    }

    @Test fun moreThanThreeBecomesOneSummary() {
        val items = listOf(item("x"), item("a", "فوتبال جهان", 1), item("b", "فوتبال جهان", 2), item("c", "هوش مصنوعی", 3), item("d", "فوتبال جهان", 4))
        val p = NotifyLogic.plan(feed(items), st(seen = listOf("x")), now)
        assertEquals(1, p.msgs.size)
        val m = p.msgs[0]
        assertEquals("batch", m.tag)
        assertEquals("۴ خبر تازه در دستیار خبری", m.title)
        assertEquals("عنوان d\nفوتبال جهان ۳، هوش مصنوعی ۱", m.body)
        assertEquals(NotifyLogic.SITE, m.url)
    }

    @Test fun categoryFilterFollowsTheSite() {
        val items = listOf(item("x"), item("a", "فوتبال جهان"), item("b", "مالیات و حسابداری"))
        val p = NotifyLogic.plan(feed(items), st(seen = listOf("x"), cats = setOf("مالیات و حسابداری")), now)
        assertEquals(listOf("b"), p.msgs.map { it.tag })
        assertTrue("filtered-out items are still marked seen", p.seen.containsAll(listOf("a", "b")))
    }

    @Test fun noRepeatsOnTheNextPoll() {
        val f = feed(listOf(item("x"), item("a")))
        val p1 = NotifyLogic.plan(f, st(seen = listOf("x")), now)
        assertEquals(1, p1.msgs.size)
        val p2 = NotifyLogic.plan(f, st(seen = p1.seen), now + 15 * 60_000L)
        assertTrue(p2.msgs.isEmpty())
    }

    @Test fun seenListIsCapped() {
        val old = (1..900).map { "o$it" }
        val p = NotifyLogic.plan(feed(listOf(item("a"))), st(seen = old), now)
        assertEquals(NotifyLogic.SEEN_CAP, p.seen.size)
        assertEquals("a", p.seen[0])
    }

    @Test fun fplDeadlineOncePerGameweekInsideTheWindow() {
        val dl = NotifyLogic.parseIso("2026-12-26T11:00:00Z")
        val early = NotifyLogic.plan(feed(listOf(item("a")), gw = 17, dl = dl), st(seen = listOf("a")), dl - 3 * 3_600_000L)
        assertTrue(early.msgs.isEmpty())
        val t = dl - (2 * 60 + 5) * 60_000L
        val p = NotifyLogic.plan(feed(listOf(item("a")), gw = 17, dl = dl), st(seen = listOf("a")), t)
        assertEquals(1, p.msgs.size)
        assertEquals("ددلاین فانتزی هفته ۱۷", p.msgs[0].title)
        assertEquals("۲ ساعت و ۵ دقیقه مونده، ساعت ۱۴:۳۰. تیم و کاپیتانت رو چک کن.", p.msgs[0].body)
        assertEquals(NotifyLogic.SITE + "?fpl=1", p.msgs[0].url)
        assertEquals(NotifyLogic.CH_FPL, p.msgs[0].channel)
        val again = NotifyLogic.plan(feed(listOf(item("a")), gw = 17, dl = dl), st(seen = listOf("a"), fpl = p.fplSent), t + 15 * 60_000L)
        assertTrue(again.msgs.isEmpty())
        val after = NotifyLogic.plan(feed(listOf(item("a")), gw = 17, dl = dl), st(seen = listOf("a")), dl + 60_000L)
        assertTrue(after.msgs.isEmpty())
    }

    @Test fun staleNewsAtMostEverySixHours() {
        val gen = now - 4 * 3_600_000L
        val p = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a")), now)
        assertEquals(listOf("stale"), p.msgs.map { it.tag })
        assertEquals("۴ ساعته خبر تازه‌ای جمع نشده. آخرین آپدیت: ساعت ۰۸:۳۰", p.msgs[0].body)
        val q = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a"), stale = p.staleLastMs), now + 2 * 3_600_000L)
        assertTrue(q.msgs.isEmpty())
        val r = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a"), stale = p.staleLastMs), now + 6 * 3_600_000L)
        assertEquals(1, r.msgs.size)
        val fresh = NotifyLogic.plan(feed(listOf(item("a"))), st(seen = listOf("a"), stale = p.staleLastMs), now)
        assertEquals(0L, fresh.staleLastMs)
    }
}
