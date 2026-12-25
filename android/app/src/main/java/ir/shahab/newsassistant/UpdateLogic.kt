package ir.shahab.newsassistant

/** Pure update-check rules (unit-tested). Release tags are app-v1.0.<run>; versionCode = <run>. */
object UpdateLogic {
    const val DAY_MS = 24L * 3600L * 1000L
    private val TAG = Regex("^app-v(\\d+)\\.(\\d+)\\.(\\d+)$")

    /** build number (= versionCode) from a release tag, or null for other tags */
    fun buildOf(tag: String?): Int? {
        val m = TAG.find((tag ?: "").trim()) ?: return null
        return m.groupValues[3].toIntOrNull()
    }

    fun isNewer(tag: String?, currentCode: Int): Boolean {
        val b = buildOf(tag) ?: return false
        return b > currentCode
    }

    /** at most once per day; a clock moved backwards also allows a check */
    fun shouldCheck(lastCheckMs: Long, nowMs: Long): Boolean =
        lastCheckMs <= 0L || nowMs - lastCheckMs >= DAY_MS || nowMs < lastCheckMs
}
