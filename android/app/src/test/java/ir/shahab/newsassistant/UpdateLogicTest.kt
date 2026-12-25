package ir.shahab.newsassistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateLogicTest {
    @Test fun parsesReleaseTags() {
        assertEquals(7, UpdateLogic.buildOf("app-v1.0.7"))
        assertEquals(12, UpdateLogic.buildOf(" app-v1.0.12 "))
        assertNull(UpdateLogic.buildOf("app-proto-1"))
        assertNull(UpdateLogic.buildOf("v1.0.7"))
        assertNull(UpdateLogic.buildOf(null))
    }

    @Test fun newerOnlyWhenTheBuildIsHigher() {
        assertTrue(UpdateLogic.isNewer("app-v1.0.8", 7))
        assertFalse(UpdateLogic.isNewer("app-v1.0.7", 7))
        assertFalse(UpdateLogic.isNewer("app-v1.0.6", 7))
        assertFalse(UpdateLogic.isNewer("something-else", 7))
    }

    @Test fun onceADay() {
        val d = UpdateLogic.DAY_MS
        assertTrue(UpdateLogic.shouldCheck(0L, 1_000L))
        assertFalse(UpdateLogic.shouldCheck(10 * d, 10 * d + d - 1))
        assertTrue(UpdateLogic.shouldCheck(10 * d, 11 * d))
        assertTrue("clock moved back", UpdateLogic.shouldCheck(10 * d, 9 * d))
    }
}
