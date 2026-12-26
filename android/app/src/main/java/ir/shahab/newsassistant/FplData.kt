package ir.shahab.newsassistant

import android.content.Context
import ir.shahab.newsassistant.FplLogic.Event
import ir.shahab.newsassistant.FplLogic.Fixture
import ir.shahab.newsassistant.FplLogic.Live
import ir.shahab.newsassistant.FplLogic.Pick
import ir.shahab.newsassistant.FplLogic.Player
import ir.shahab.newsassistant.FplLogic.Snap
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * FPL data the app keeps on the phone (1.0.4), so reminders, warnings, alerts and the widget work in the
 * background and offline: GW deadlines, a slim player table, fixtures per GW, the last synced squad
 * (from the app's FPL sign-in), the owner's public picks, last live data. Public FPL API, no rival data.
 */
object FplData {
    private const val API = "https://fantasy.premierleague.com/api/"
    private const val UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
    private fun p(ctx: Context) = ctx.getSharedPreferences("fpl_data", Context.MODE_PRIVATE)

    fun get(u: String, token: String? = null): String? = try {
        val c = URL(u).openConnection() as HttpURLConnection
        c.connectTimeout = 15000; c.readTimeout = 25000
        c.setRequestProperty("Accept", "application/json")
        c.setRequestProperty("User-Agent", UA)
        if (token != null) c.setRequestProperty("X-API-Authorization", "Bearer $token")
        if (c.responseCode in 200..299) c.inputStream.bufferedReader().use { it.readText() } else null
    } catch (e: Exception) { null }

    // ---------- events (deadlines) ----------
    fun events(ctx: Context): List<Event> = try {
        val a = JSONArray(p(ctx).getString("events", "[]"))
        (0 until a.length()).map { val o = a.getJSONObject(it); Event(o.getInt("id"), o.getLong("dl"), o.optBoolean("f")) }
    } catch (e: Exception) { emptyList() }

    private fun saveEvents(ctx: Context, ev: List<Event>) {
        val a = JSONArray(); ev.forEach { a.put(JSONObject().put("id", it.id).put("dl", it.deadlineMs).put("f", it.finished)) }
        p(ctx).edit().putString("events", a.toString()).apply()
    }

    /** data/notify.json carries the next GW + deadline: keeps reminders right when FPL itself is unreachable */
    fun mergeFeedDeadline(ctx: Context, gw: Int?, dl: Long): Boolean {
        if (gw == null || dl <= 0) return false
        val ev = events(ctx).toMutableList()
        val i = ev.indexOfFirst { it.id == gw }
        if (i >= 0 && ev[i].deadlineMs == dl) return false
        if (i >= 0) ev[i] = ev[i].copy(deadlineMs = dl) else ev += Event(gw, dl)
        saveEvents(ctx, ev.sortedBy { it.id })
        return true
    }

    // ---------- players ----------
    fun players(ctx: Context): Map<Int, Player> = try {
        val o = JSONObject(p(ctx).getString("players", "{}"))
        val m = HashMap<Int, Player>()
        o.keys().forEach { k ->
            val a = o.getJSONArray(k)
            m[k.toInt()] = Player(k.toInt(), a.getString(0), a.getInt(1), a.getInt(2), a.getString(3),
                if (a.isNull(4)) null else a.getInt(4), a.getString(5), a.getInt(6))
        }
        m
    } catch (e: Exception) { emptyMap() }

    private fun savePlayers(ctx: Context, m: Map<Int, Player>) {
        val o = JSONObject()
        m.values.forEach { o.put(it.id.toString(), JSONArray().put(it.name).put(it.team).put(it.type).put(it.status).put(it.chance ?: JSONObject.NULL).put(it.news).put(it.cost)) }
        p(ctx).edit().putString("players", o.toString()).putLong("playersAt", System.currentTimeMillis()).apply()
    }

    fun playersAt(ctx: Context) = p(ctx).getLong("playersAt", 0L)

    data class Boot(val events: List<Event>, val players: Map<Int, Player>)

    fun parseBootstrap(j: JSONObject): Boot {
        val ea = j.optJSONArray("events") ?: JSONArray()
        val ev = (0 until ea.length()).mapNotNull { k ->
            val o = ea.optJSONObject(k) ?: return@mapNotNull null
            val dl = NotifyLogic.parseIso(o.optString("deadline_time"))
            if (dl <= 0) null else Event(o.optInt("id"), dl, o.optBoolean("finished"))
        }
        val pa = j.optJSONArray("elements") ?: JSONArray()
        val pl = HashMap<Int, Player>()
        for (k in 0 until pa.length()) {
            val o = pa.optJSONObject(k) ?: continue
            val id = o.optInt("id"); if (id <= 0) continue
            pl[id] = Player(id, o.optString("web_name"), o.optInt("team"), o.optInt("element_type"), o.optString("status", "a"),
                if (o.isNull("chance_of_playing_next_round")) null else o.optInt("chance_of_playing_next_round"),
                o.optString("news", ""), o.optInt("now_cost"))
        }
        return Boot(ev, pl)
    }

    /**
     * bootstrap-static, at most every 2 h (every hour within a day of a deadline; [force] when older than 20 min).
     * Returns (old players, new players) when fresh data came in, else null.
     */
    fun refreshBootstrap(ctx: Context, force: Boolean = false): Pair<Map<Int, Player>, Map<Int, Player>>? {
        val now = System.currentTimeMillis()
        val age = now - playersAt(ctx)
        val nx = FplLogic.nextEvent(events(ctx), now)
        val every = if (force) 20 * FplLogic.MIN else if (nx != null && nx.deadlineMs - now < 24 * FplLogic.HOUR) FplLogic.HOUR else 2 * FplLogic.HOUR
        if (age in 0 until every) return null
        val txt = get(API + "bootstrap-static/") ?: return null
        val b = try { parseBootstrap(JSONObject(txt)) } catch (e: Exception) { return null }
        if (b.players.isEmpty() || b.events.isEmpty()) return null
        val old = players(ctx)
        saveEvents(ctx, b.events)
        savePlayers(ctx, b.players)
        return old to b.players
    }

    // ---------- fixtures ----------
    fun parseFixtures(a: JSONArray): List<Fixture> = (0 until a.length()).mapNotNull { k ->
        val o = a.optJSONObject(k) ?: return@mapNotNull null
        Fixture(if (o.isNull("event")) null else o.optInt("event"), o.optInt("team_h"), o.optInt("team_a"),
            NotifyLogic.parseIso(o.optString("kickoff_time")), o.optBoolean("started"),
            o.optBoolean("finished") || o.optBoolean("finished_provisional"))
    }

    /** fixtures of [gw]; cached, refetched after [maxAge] (shorter while matches are on) */
    fun fixtures(ctx: Context, gw: Int, maxAge: Long): List<Fixture>? {
        val pr = p(ctx)
        val now = System.currentTimeMillis()
        val cached = try { if (pr.getInt("fixGw", -1) == gw) parseFixtures(JSONArray(pr.getString("fix", "[]"))) else null } catch (e: Exception) { null }
        if (cached != null && now - pr.getLong("fixAt", 0L) in 0 until maxAge) return cached
        val txt = get(API + "fixtures/?event=$gw") ?: return cached
        val arr = try { JSONArray(txt) } catch (e: Exception) { return cached }
        pr.edit().putInt("fixGw", gw).putString("fix", arr.toString()).putLong("fixAt", now).apply()
        return parseFixtures(arr)
    }

    // ---------- live ----------
    fun parseLive(j: JSONObject): Map<Int, Live> {
        val a = j.optJSONArray("elements") ?: JSONArray()
        val m = HashMap<Int, Live>()
        for (k in 0 until a.length()) {
            val o = a.optJSONObject(k) ?: continue
            val s = o.optJSONObject("stats") ?: continue
            m[o.optInt("id")] = Live(s.optInt("minutes"), s.optInt("goals_scored"), s.optInt("assists"), s.optInt("clean_sheets"), s.optInt("bonus"), s.optInt("total_points"))
        }
        return m
    }

    /** event/{gw}/live, slimmed to the squad players + points; cached copy when offline */
    fun live(ctx: Context, gw: Int, fetch: Boolean): Map<Int, Live>? {
        val pr = p(ctx)
        if (fetch) {
            val txt = get(API + "event/$gw/live/")
            if (txt != null) {
                val m = try { parseLive(JSONObject(txt)) } catch (e: Exception) { null }
                if (m != null) {
                    val o = JSONObject()
                    m.forEach { (id, l) -> if (l.minutes > 0 || l.points != 0) o.put(id.toString(), JSONArray().put(l.minutes).put(l.goals).put(l.assists).put(l.cs).put(l.bonus).put(l.points)) }
                    pr.edit().putInt("liveGw", gw).putString("live", o.toString()).putLong("liveAt", System.currentTimeMillis()).apply()
                    return m
                }
            }
        }
        if (pr.getInt("liveGw", -1) != gw) return null
        return try {
            val o = JSONObject(pr.getString("live", "{}")); val m = HashMap<Int, Live>()
            o.keys().forEach { k -> val a = o.getJSONArray(k); m[k.toInt()] = Live(a.getInt(0), a.getInt(1), a.getInt(2), a.getInt(3), a.getInt(4), a.getInt(5)) }
            m
        } catch (e: Exception) { null }
    }

    fun liveAt(ctx: Context, gw: Int): Long = if (p(ctx).getInt("liveGw", -1) == gw) p(ctx).getLong("liveAt", 0L) else 0L

    // ---------- squad ----------
    fun parsePicks(a: JSONArray?): List<Pick> {
        if (a == null) return emptyList()
        return (0 until a.length()).mapNotNull { k ->
            val o = a.optJSONObject(k) ?: return@mapNotNull null
            Pick(o.optInt("element"), o.optInt("position"), o.optInt("multiplier", if (o.optInt("position") <= 11) 1 else 0),
                o.optBoolean("is_captain"), o.optBoolean("is_vice_captain"))
        }.filter { it.el > 0 }
    }

    /** the app's FPL sync result ({ok, me, team:{picks, chips, transfers}, at}) */
    fun saveTeam(ctx: Context, r: JSONObject) {
        val team = r.optJSONObject("team") ?: return
        if (team.optJSONArray("picks") == null) return
        val entry = r.optJSONObject("me")?.optLong("entry") ?: 0L
        p(ctx).edit().putString("team", JSONObject().put("team", team).put("entry", entry).put("at", System.currentTimeMillis()).toString()).apply()
    }

    data class Team(val entry: Long, val picks: List<Pick>, val transfers: FplLogic.Transfers?, val at: Long)

    fun parseTeam(team: JSONObject, entry: Long, at: Long): Team {
        val tr = team.optJSONObject("transfers")
        val t = if (tr == null) null else FplLogic.Transfers(if (tr.isNull("limit")) null else tr.optInt("limit"), tr.optInt("made"))
        return Team(entry, parsePicks(team.optJSONArray("picks")), t, at)
    }

    fun cachedTeam(ctx: Context): Team? = try {
        val o = JSONObject(p(ctx).getString("team", "") ?: "")
        parseTeam(o.getJSONObject("team"), o.optLong("entry"), o.optLong("at"))
    } catch (e: Exception) { null }

    /** signed-in squad right now (token still valid), saved as the cache; else the cached one */
    fun teamNow(ctx: Context): Team? {
        val store = TokenStore(ctx)
        val t = try { store.load() } catch (e: Exception) { null }
        if (t != null && t.expMs > System.currentTimeMillis() + 60_000) {
            val me = get(API + "me/", t.token)?.let { try { JSONObject(it) } catch (e: Exception) { null } }
            val entry = me?.optJSONObject("player")?.optLong("entry") ?: 0L
            if (entry > 0) {
                val tm = get(API + "my-team/$entry/", t.token)?.let { try { JSONObject(it) } catch (e: Exception) { null } }
                if (tm != null && tm.optJSONArray("picks") != null) {
                    val team = JSONObject().put("picks", tm.optJSONArray("picks")).put("chips", tm.optJSONArray("chips") ?: JSONArray())
                        .put("transfers", tm.optJSONObject("transfers") ?: JSONObject.NULL)
                    saveTeam(ctx, JSONObject().put("team", team).put("me", JSONObject().put("entry", entry)))
                }
            }
        }
        return cachedTeam(ctx)
    }

    fun entryId(ctx: Context): Long {
        val e = try { TokenStore(ctx).entry } catch (x: Exception) { 0L }
        return if (e > 0) e else (cachedTeam(ctx)?.entry?.takeIf { it > 0 } ?: FplLogic.OWNER)
    }

    /** public picks of [entry] for a GW whose deadline passed (cached per entry+gw) */
    fun publicPicks(ctx: Context, entry: Long, gw: Int): List<Pick>? {
        val pr = p(ctx); val key = "$entry:$gw"
        if (pr.getString("pubKey", "") == key) return parsePicks(try { JSONArray(pr.getString("pub", "[]")) } catch (e: Exception) { null })
        val txt = get(API + "entry/$entry/event/$gw/picks/") ?: return null
        val a = try { JSONObject(txt).optJSONArray("picks") } catch (e: Exception) { null } ?: return null
        pr.edit().putString("pubKey", key).putString("pub", a.toString()).apply()
        return parsePicks(a)
    }

    /** squad for own-player alerts: the synced team, else the owner/synced entry's latest public picks */
    fun squad(ctx: Context): Set<Int> {
        cachedTeam(ctx)?.picks?.takeIf { it.isNotEmpty() }?.let { return it.map { p -> p.el }.toSet() }
        val cur = FplLogic.currentEvent(events(ctx), System.currentTimeMillis()) ?: return emptySet()
        return publicPicks(ctx, entryId(ctx), cur.id)?.map { it.el }?.toSet() ?: emptySet()
    }

    // ---------- player snapshot + sent keys ----------
    fun snaps(ctx: Context): Map<Int, Snap> = players(ctx).mapValues { FplLogic.snapOf(it.value) }

    fun sentKeys(ctx: Context): List<String> = try {
        val a = JSONArray(p(ctx).getString("sent", "[]")); (0 until a.length()).map { a.getString(it) }
    } catch (e: Exception) { emptyList() }

    fun saveSent(ctx: Context, keys: List<String>) { p(ctx).edit().putString("sent", JSONArray(keys).toString()).apply() }

    // ---------- widget figures ----------
    fun savePoints(ctx: Context, gw: Int, pts: Int) { p(ctx).edit().putInt("ptsGw", gw).putInt("pts", pts).putLong("ptsAt", System.currentTimeMillis()).apply() }
    fun points(ctx: Context): Triple<Int, Int, Long>? {
        val pr = p(ctx); val gw = pr.getInt("ptsGw", -1)
        return if (gw < 0) null else Triple(gw, pr.getInt("pts", 0), pr.getLong("ptsAt", 0L))
    }
}
