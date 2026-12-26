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
    private fun st(seen: List<String> = emptyList(), cats: Set<String> = emptySet(), stale: Long = 0L) = State(seen, cats, stale)

    @Test fun parseIsoFormats() {
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00:00Z"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T14:30:00+03:30"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00:00.123456+00:00"))
        assertEquals(1798282800000L, NotifyLogic.parseIso("2026-12-26T11:00Z"))
        assertEquals(0L, NotifyLogic.parseIso("nope"))
        assertEquals(0L, NotifyLogic.parseIso(null))
    }

    @Test fun firstRunShowsOnlyTheNewestOfTheLast30Minutes() {
        // now = 09:00Z; items at 08:00, 08:35, 08:40, 08:45, 08:50 → the newest 3 inside 30 min (08:50, 08:45, 08:40)
        val items = listOf(item("old", min = 0).copy(pub = "2026-12-26T08:00:00Z"), item("a", min = 35), item("b", min = 40), item("c", min = 45), item("d", min = 50))
        val p = NotifyLogic.plan(feed(items), st(), now)
        assertEquals(listOf("d", "c", "b"), p.msgs.map { it.tag })
        assertEquals(listOf("old", "a", "b", "c", "d"), p.seen)
        assertEquals(3, p.newsCount)
    }

    @Test fun firstRunWithNothingRecentIsSilent() {
        val p = NotifyLogic.plan(feed(listOf(item("a", min = 10), item("b", min = 20))), st(), now)
        assertTrue(p.msgs.isEmpty())
        assertEquals(listOf("a", "b"), p.seen)
    }

    @Test fun firstRunRespectsCategories() {
        val items = listOf(item("a", "فوتبال جهان", 50), item("b", "مالیات و حسابداری", 45))
        val p = NotifyLogic.plan(feed(items), st(cats = setOf("مالیات و حسابداری")), now)
        assertEquals(listOf("b"), p.msgs.map { it.tag })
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
        assertEquals("4 خبر تازه در دستیار خبری", m.title)
        assertEquals("عنوان d\nفوتبال جهان 3، هوش مصنوعی 1", m.body)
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

    @Test fun staleNewsAtMostEverySixHours() {
        val gen = now - 4 * 3_600_000L
        val p = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a")), now)
        assertEquals(listOf("stale"), p.msgs.map { it.tag })
        assertEquals("4 ساعته خبر تازه‌ای جمع نشده. آخرین آپدیت: ساعت 08:30", p.msgs[0].body)
        val q = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a"), stale = p.staleLastMs), now + 2 * 3_600_000L)
        assertTrue(q.msgs.isEmpty())
        val r = NotifyLogic.plan(feed(listOf(item("a")), gen = gen), st(seen = listOf("a"), stale = p.staleLastMs), now + 6 * 3_600_000L)
        assertEquals(1, r.msgs.size)
        val fresh = NotifyLogic.plan(feed(listOf(item("a"))), st(seen = listOf("a"), stale = p.staleLastMs), now)
        assertEquals(0L, fresh.staleLastMs)
    }
}
