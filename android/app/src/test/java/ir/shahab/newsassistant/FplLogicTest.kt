package ir.shahab.newsassistant

import ir.shahab.newsassistant.FplLogic.Alert
import ir.shahab.newsassistant.FplLogic.Event
import ir.shahab.newsassistant.FplLogic.Fixture
import ir.shahab.newsassistant.FplLogic.Live
import ir.shahab.newsassistant.FplLogic.Pick
import ir.shahab.newsassistant.FplLogic.Player
import ir.shahab.newsassistant.FplLogic.Toggles
import ir.shahab.newsassistant.FplLogic.Transfers
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FplLogicTest {
    private val H = FplLogic.HOUR
    private val M = FplLogic.MIN
    // GW18 deadline 2026-12-30 18:30 UTC (= 22:00 Tehran, a Wednesday)
    private val dl18 = NotifyLogic.parseIso("2026-12-30T18:30:00Z")
    private val dl19 = dl18 + 3 * 24 * H
    private val events = listOf(Event(17, dl18 - 4 * 24 * H, false), Event(18, dl18), Event(19, dl19))

    // ---------- deadline schedule ----------
    @Test fun scheduleAllLeadsForNextTwoDeadlines() {
        val now = dl18 - 3 * 24 * H
        val r = FplLogic.schedule(events, now)
        assertEquals(6, r.size)
        assertEquals(listOf("24h", "2h", "30m", "24h", "2h", "30m"), r.map { it.kind })
        assertEquals(listOf(18, 18, 18, 19, 19, 19), r.map { it.gw })
        assertEquals(dl18 - 24 * H, r[0].atMs)
        assertEquals(dl18 - 2 * H, r[1].atMs)
        assertEquals(dl18 - 30 * M, r[2].atMs)
    }

    @Test fun schedulePastLeadsAreSkippedAndSentOnesTooAndMissedOneFiresNow() {
        val now = dl18 - 5 * H
        val r = FplLogic.schedule(events, now, count = 1)
        assertEquals(listOf("2h", "30m"), r.map { it.kind })
        // 10 min after the 2 h mark (phone was off): fire now, once
        val late = dl18 - 2 * H + 10 * M
        val r2 = FplLogic.schedule(events, late, count = 1)
        assertEquals(listOf("2h", "30m"), r2.map { it.kind })
        assertEquals(late, r2[0].atMs)
        val r3 = FplLogic.schedule(events, late, sent = setOf(FplLogic.sentKey(18, "2h")), count = 1)
        assertEquals(listOf("30m"), r3.map { it.kind })
        // too late (> 20 min after) → not fired
        val r4 = FplLogic.schedule(events, dl18 - 2 * H + 40 * M, count = 1)
        assertEquals(listOf("30m"), r4.map { it.kind })
        // after the deadline the next GW's reminders come
        val r5 = FplLogic.schedule(events, dl18 + M, count = 1)
        assertEquals(listOf(19, 19, 19), r5.map { it.gw })
    }

    @Test fun requestCodesAreDistinct() {
        val r = FplLogic.schedule(events, dl18 - 3 * 24 * H)
        assertEquals(r.size, r.map { FplLogic.requestCode(it) }.toSet().size)
    }

    @Test fun leftTextAndDeadlineCopy() {
        assertEquals("1 روز و 4 ساعت", FplLogic.leftText(28 * H + 10 * M))
        assertEquals("2 ساعت", FplLogic.leftText(2 * H))
        assertEquals("1 ساعت و 5 دقیقه", FplLogic.leftText(H + 5 * M))
        assertEquals("30 دقیقه", FplLogic.leftText(30 * M))
        assertEquals("ددلاین فانتزی هفته 18", FplLogic.deadlineTitle(18))
        assertEquals("2 ساعت مونده · چهارشنبه 22:00. تیم و کاپیتانت رو چک کن.", FplLogic.deadlineBody(dl18, dl18 - 2 * H))
    }

    @Test fun currentAndNextEvent() {
        assertEquals(17, FplLogic.currentEvent(events, dl18 - H)?.id)
        assertEquals(18, FplLogic.nextEvent(events, dl18 - H)?.id)
        assertEquals(18, FplLogic.currentEvent(events, dl18 + H)?.id)
    }

    // ---------- lineup warnings ----------
    private fun pl(id: Int, name: String, team: Int, type: Int = 3, status: String = "a", chance: Int? = null, news: String = "", cost: Int = 60) =
        Player(id, name, team, type, status, chance, news, cost)
    private val players = mapOf(
        1 to pl(1, "Raya", 1, 1), 2 to pl(2, "Gabriel", 1, 2), 3 to pl(3, "Saka", 1, 3, "d", 50, "Hamstring - 50% chance of playing"),
        4 to pl(4, "Salah", 12, 3), 5 to pl(5, "Haaland", 13, 4), 6 to pl(6, "Isak", 15, 4, "i", 0, "Groin injury"),
        7 to pl(7, "Palmer", 7, 3), 8 to pl(8, "Mbeumo", 14, 3, "a", 75), 9 to pl(9, "Gvardiol", 13, 2),
        10 to pl(10, "Timber", 1, 2), 11 to pl(11, "Wood", 17, 4), 12 to pl(12, "Bench1", 7, 1),
        13 to pl(13, "Bench2", 12, 2), 14 to pl(14, "Bench3", 15, 3, "i", 0), 15 to pl(15, "Bench4", 17, 2))
    private fun picks(cap: Int = 4, vice: Int = 5) = (1..15).map { Pick(it, it, if (it <= 11) (if (it == cap) 2 else 1) else 0, it == cap, it == vice) }
    private val fx18 = listOf(Fixture(18, 1, 12, dl18 + 2 * H, false, false), Fixture(18, 13, 15, dl18 + 3 * H, false, false),
        Fixture(18, 7, 14, dl18 + 4 * H, false, false))   // team 17 (Wood, Bench4) has no fixture → blank

    @Test fun lineupIssuesFlagsInjuredBlankAndFreeTransfers() {
        val i = FplLogic.lineupIssues(picks(), players, fx18, 18, Transfers(2, 1))
        assertEquals(listOf(
            "در ترکیب: Saka (مشکوک 50%)، Isak (مصدوم)",
            "بدون بازی در ترکیب: Wood",
            "1 انتقال رایگان استفاده نشده"), i)
    }

    @Test fun lineupIssuesCaptainAndVice() {
        val i = FplLogic.lineupIssues(picks(cap = 6, vice = 11), players, fx18, 18, Transfers(1, 1))
        assertEquals("کاپیتان Isak: مصدوم", i[0])
        assertEquals("کمک‌کاپیتان Wood: این هفته بازی نداره", i[1])
        assertTrue(i.none { it.contains("انتقال") })
        assertFalse("captain not repeated in the XI line", i.drop(2).any { it.contains("Isak") })
    }

    @Test fun chance75IsFineAndBenchIsIgnoredAndCleanTeamHasNoIssues() {
        val ok = players.toMutableMap()
        ok[3] = pl(3, "Saka", 1); ok[6] = pl(6, "Isak", 15, 4); ok[11] = pl(11, "Wood", 13, 4)
        assertTrue(FplLogic.lineupIssues(picks(), ok, fx18, 18, Transfers(1, 1)).isEmpty())
        assertTrue("wildcard / free hit: limit null", FplLogic.lineupIssues(picks(), ok, fx18, 18, Transfers(null, 4)).isEmpty())
        // unknown fixtures: no blank check
        assertTrue(FplLogic.lineupIssues(picks(), ok, null, 18, null).isEmpty())
    }

    // ---------- own-player alerts + dedupe ----------
    @Test fun statusAndPriceChangesOnlyForSquadWithBaseline() {
        val prev = players.mapValues { FplLogic.snapOf(it.value) }
        val cur = players.toMutableMap()
        cur[4] = pl(4, "Salah", 12, 3, "d", 75, "Knock - 75% chance of playing")
        cur[5] = pl(5, "Haaland", 13, 4, cost = 61)
        cur[3] = pl(3, "Saka", 1, 3)                 // back to fit
        cur[7] = pl(7, "Palmer", 7, 3, cost = 59)    // not in squad
        val a = FplLogic.playerChanges(prev, cur, setOf(3, 4, 5), Toggles())
        assertEquals(listOf("Saka: دوباره آماده ✅", "Salah: مشکوک 75% — Knock - 75% chance of playing", "Haaland ↑ 6.1 (گرون شد)"), a.map { it.text })
        assertTrue(FplLogic.playerChanges(emptyMap(), cur, setOf(4), Toggles()).isEmpty())
        assertEquals(listOf("price"), FplLogic.playerChanges(prev, cur, setOf(4, 5), Toggles(status = false)).map { it.type })
    }

    @Test fun liveAlertsGoalsAssistsBonusAndCleanSheetAfterFinish() {
        val live = mapOf(4 to Live(90, 2, 1, 0, 3, 18), 2 to Live(90, 0, 0, 1, 0, 6), 5 to Live(90, 0, 0, 1, 0, 2))
        val notFinished = FplLogic.liveAlerts(18, live, setOf(2, 4, 5), players, emptySet(), Toggles())
        assertEquals(listOf("⚽ گل Salah", "⚽ گل Salah (گل 2)", "🅰️ پاس گل Salah", "⭐ 3 بونوس Salah"), notFinished.map { it.text })
        val finished = FplLogic.liveAlerts(18, live, setOf(2, 4, 5), players, setOf(1, 13), Toggles())
        assertTrue(finished.any { it.text == "🧤 کلین‌شیت Gabriel" })
        assertFalse("forwards get no clean-sheet alert", finished.any { it.text.contains("Haaland") })
        assertTrue(FplLogic.liveAlerts(18, live, setOf(4), players, emptySet(), Toggles(live = false)).isEmpty())
    }

    @Test fun dedupeSendsEachEventOnceAndTheSecondGoalIsNew() {
        val one = FplLogic.liveAlerts(18, mapOf(4 to Live(30, 1, 0, 0, 0, 7)), setOf(4), players, emptySet(), Toggles())
        val (f1, k1) = FplLogic.dedupe(one, emptyList())
        assertEquals(1, f1.size)
        val (f2, k2) = FplLogic.dedupe(one, k1)
        assertTrue(f2.isEmpty())
        assertEquals(k1, k2)
        val two = FplLogic.liveAlerts(18, mapOf(4 to Live(60, 2, 0, 0, 0, 12)), setOf(4), players, emptySet(), Toggles())
        val (f3, _) = FplLogic.dedupe(two, k2)
        assertEquals(listOf("g:18:4:2"), f3.map { it.key })
        // duplicates inside one batch collapse too, and the key list is capped
        val (f4, k4) = FplLogic.dedupe(listOf(Alert("x", "live", "a"), Alert("x", "live", "a")), (1..900).map { "o$it" }, cap = 800)
        assertEquals(1, f4.size)
        assertEquals(800, k4.size)
        assertEquals("x", k4.last())
    }

    @Test fun alertMessagesSummariseAboveThree() {
        val a = (1..4).map { Alert("k$it", "live", "t$it") }
        assertEquals(listOf("4 خبر از بازیکن‌هات" to "t1\nt2\nt3\nt4"), FplLogic.alertMsgs(a))
        assertEquals(listOf("قیمت بازیکنت" to "x"), FplLogic.alertMsgs(listOf(Alert("p", "price", "x"))))
    }

    @Test fun liveWindowAndPoints() {
        val fx = listOf(Fixture(18, 1, 12, dl18 + 2 * H, true, false))
        assertFalse(FplLogic.liveWindow(fx, 18, dl18 + H))
        assertTrue(FplLogic.liveWindow(fx, 18, dl18 + 3 * H))
        val done = listOf(Fixture(18, 1, 12, dl18 + 2 * H, true, true))
        assertTrue(FplLogic.liveWindow(done, 18, dl18 + 6 * H))
        assertFalse(FplLogic.liveWindow(done, 18, dl18 + 8 * H))
        val live = mapOf(4 to Live(90, 1, 0, 0, 0, 8), 1 to Live(90, 0, 0, 1, 0, 6), 12 to Live(90, 0, 0, 0, 0, 2))
        assertEquals(8 * 2 + 6, FplLogic.livePoints(picks(), live))
    }
}
