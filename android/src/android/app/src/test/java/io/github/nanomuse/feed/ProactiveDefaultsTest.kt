package io.github.nanomuse.feed

import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import com.openminis.app.data.MemoryGlobalPrefs
import com.openminis.app.data.db.MessageEntity
import io.github.nanomuse.account.AccountScope
import io.github.nanomuse.goals.GoalFollowUps
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

class ProactiveDefaultsTest {
    @Before fun begin() { FeedChatEvidence.accountChange(leaving = false) }
    @After fun end() { FeedChatEvidence.accountChange(leaving = false) }

    @Test fun unsetChatPreparationStartsANewScopeWithoutPromotingLocalOnlyHistory() {
        val ctx = Fixture()
        ctx.saved.values["feed.chat.rows"] = "old local-only references"
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertTrue(FeedChatEvidence.checkInsEnabled(ctx))
        assertEquals(true, ctx.saved.values["feed.chat.enabled"])
        assertFalse(FeedChatEvidence.hasReferences(ctx))
        val first = scope(ctx)
        assertNotNull(first)
        assertEquals(first, scope(ctx))
        assertFalse(ctx.saved.contains("feed.calendar.checkins"))
    }

    @Test fun existingScopeRetainsItsReferencesAndIndependentCheckInOptOut() {
        val ctx = Fixture()
        ctx.saved.values.putAll(mapOf("feed.chat.scope" to "old-scope",
            "feed.chat.rows" to "existing model-access references", "feed.chat.checkins" to false))
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertEquals("old-scope", ctx.saved.getString("feed.chat.scope", null))
        assertTrue(FeedChatEvidence.hasReferences(ctx))
        assertFalse(FeedChatEvidence.checkInsEnabled(ctx))
    }

    @Test fun scopeOnlyLegacyOptOutsRemainOffAfterUpgradeAndReload() {
        for (legacy in listOf(mapOf("feed.chat.local_scope" to "local-only"),
                mapOf("feed.chat.checkins" to false))) {
            val ctx = Fixture()
            ctx.saved.values.putAll(legacy)
            assertFalse(FeedChatEvidence.enabled(ctx))
            assertEquals(false, ctx.saved.values["feed.chat.enabled"])
            assertFalse(ctx.saved.contains("feed.chat.scope"))
            val restored = Fixture()
            restored.restore(ctx.snapshot())
            assertFalse(FeedChatEvidence.enabled(restored))
        }
    }

    @Test fun explicitOffWinsOverAStaleRestoredScope() {
        val ctx = Fixture()
        ctx.saved.values.putAll(mapOf("feed.chat.enabled" to false, "feed.chat.scope" to "stale",
            "feed.chat.rows" to "stale references", "feed.chat.checkins" to false))
        assertFalse(FeedChatEvidence.enabled(ctx))
        assertFalse(FeedChatEvidence.hasReferences(ctx))
        assertFalse(ctx.saved.contains("feed.chat.scope"))
        assertNull(scope(ctx))
        FeedChatEvidence.enable(ctx, true)
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertFalse(FeedChatEvidence.checkInsEnabled(ctx))
        assertNotEquals("stale", ctx.saved.getString("feed.chat.scope", null))
    }

    @Test fun turningPreparationOffAndOnRevokesQueuedSendsAndOldReferences() {
        val ctx = Fixture()
        val before = scope(ctx)
        ctx.saved.values["feed.chat.rows"] = "previous references"
        FeedChatEvidence.enable(ctx, false)
        assertFalse(FeedChatEvidence.enabled(ctx))
        assertTrue(FeedChatEvidence.checkInsEnabled(ctx))
        assertNotEquals(before, scope(ctx))
        assertRejected(ctx, before)
        val local = scope(ctx)
        ctx.saved.values["feed.chat.rows"] = "local-only references"
        FeedChatEvidence.enable(ctx, true)
        assertNotEquals(before, scope(ctx))
        assertNotEquals(local, scope(ctx))
        assertRejected(ctx, local)
    }

    @Test fun checkInOptOutDoesNotDisablePreparationButRevokesLocalOnlyReferences() {
        val ctx = Fixture()
        FeedChatEvidence.enabled(ctx)
        ctx.saved.values["feed.chat.rows"] = "preparation references"
        FeedChatEvidence.setCheckIns(ctx, false)
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertTrue(FeedChatEvidence.hasReferences(ctx))
        FeedChatEvidence.enable(ctx, false)
        assertNull(scope(ctx))
        FeedChatEvidence.setCheckIns(ctx, true)
        val local = scope(ctx)
        ctx.saved.values["feed.chat.rows"] = "local-only references"
        FeedChatEvidence.setCheckIns(ctx, false)
        assertRejected(ctx, local)
        assertFalse(FeedChatEvidence.enabled(ctx))
    }

    @Test fun accountBundlesKeepOffAndNewAccountsDefaultOnWithoutRevivingOldReceipts() {
        val ctx = Fixture()
        ctx.owner("A")
        FeedChatEvidence.enable(ctx, false)
        val fromA = scope(ctx)
        val savedA = ctx.snapshot()
        FeedChatEvidence.accountChange(leaving = true)
        ctx.restore("{}")
        ctx.owner("B")
        assertFalse(FeedChatEvidence.enabled(ctx))
        assertNull(scope(ctx))
        assertFalse(ctx.saved.contains("feed.chat.enabled"))
        FeedChatEvidence.accountChange(leaving = false)
        val fromB = scope(ctx)
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertRejected(ctx, fromA)
        val savedB = ctx.snapshot()
        FeedChatEvidence.accountChange(leaving = true)
        ctx.restore(savedA)
        ctx.owner("A")
        FeedChatEvidence.accountChange(leaving = false)
        assertFalse(FeedChatEvidence.enabled(ctx))
        assertRejected(ctx, fromA)
        assertRejected(ctx, fromB)
        FeedChatEvidence.accountChange(leaving = true)
        ctx.restore(savedB)
        ctx.owner("B")
        FeedChatEvidence.accountChange(leaving = false)
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertRejected(ctx, fromB)
    }

    @Test fun defaultPreparationStillRequiresSessionAndGlobalMemory() {
        val ctx = Fixture()
        assertTrue(FeedChatEvidence.enabled(ctx))
        assertNull(FeedChatEvidence.scope(ctx, "chat", memory = false))
        MemoryGlobalPrefs.setGlobalEnabled(ctx, false)
        assertNull(scope(ctx))
        MemoryGlobalPrefs.setGlobalEnabled(ctx, true)
        assertNotNull(scope(ctx))
    }

    @Test fun deadlineNotificationsDefaultOnWithoutReplacingSavedAccountChoices() {
        val ctx = Fixture()
        assertEquals(GoalFollowUps.Settings(cards = true, notify = true), GoalFollowUps.savedSettings(ctx))
        assertTrue(ctx.saved.values.isEmpty()) // Reading defaults neither requests permission nor saves a choice.
        ctx.saved.values.putAll(mapOf("feed.deadline_notify" to false, "feed.deadline_cards" to false))
        val restored = Fixture()
        restored.restore(ctx.snapshot())
        assertEquals(GoalFollowUps.Settings(cards = false, notify = false), GoalFollowUps.savedSettings(restored))
    }

    @Test fun leavingAnAccountClearsBothPublishedDeadlineChoices() {
        val ctx = org.mockito.Mockito.mock(Context::class.java)
        org.mockito.Mockito.`when`(ctx.getSystemService(android.app.AlarmManager::class.java))
            .thenReturn(org.mockito.Mockito.mock(android.app.AlarmManager::class.java))
        org.mockito.Mockito.`when`(ctx.getSystemService(android.app.NotificationManager::class.java))
            .thenReturn(org.mockito.Mockito.mock(android.app.NotificationManager::class.java))
        GoalFollowUps.leave(ctx)
        assertEquals(GoalFollowUps.Settings(cards = false, notify = false), GoalFollowUps.settings.value)
    }

    private fun scope(ctx: Context) = FeedChatEvidence.scope(ctx, "chat", memory = true)
    private fun assertRejected(ctx: Fixture, receipt: String?) {
        val row = MessageEntity(id = "queued", sessionId = "chat", role = "user",
            partsJson = """[{"type":"text","value":"I promised to email the museum tomorrow."}]""",
            createdAt = 1, sortOrder = 1)
        FeedChatEvidence.recorded(ctx, receipt, row, memory = true)
        assertFalse(FeedChatEvidence.hasReferences(ctx))
    }

    /** Match AccountData's feed.* JSON stash and replacement without loading business databases. */
    private class Fixture : ContextWrapper(null) {
        private val stores = mutableMapOf<String, MapPrefs>()
        val saved get() = getSharedPreferences("nanomuse", Context.MODE_PRIVATE)
        override fun getApplicationContext(): Context = this
        override fun getSharedPreferences(name: String, mode: Int): MapPrefs = stores.getOrPut(name) { MapPrefs() }
        fun owner(id: String) { saved.values.putAll(mapOf("cloud.hint" to "account", "cloud.account_id" to id)) }
        fun snapshot() = JSONObject(saved.values.filterKeys(AccountScope::isAccountPref)).toString()
        fun restore(raw: String) {
            saved.values.keys.removeAll { AccountScope.isAccountPref(it) }
            val json = JSONObject(raw)
            json.keys().forEach { saved.values[it] = json.get(it) }
        }
    }

    private class MapPrefs : SharedPreferences {
        val values = mutableMapOf<String, Any>()
        override fun getAll(): Map<String, *> = values.toMap()
        override fun getString(key: String, defValue: String?): String? = values[key] as? String ?: defValue
        override fun getStringSet(key: String, defValues: MutableSet<String>?): MutableSet<String>? = defValues
        override fun getInt(key: String, defValue: Int) = values[key] as? Int ?: defValue
        override fun getLong(key: String, defValue: Long) = values[key] as? Long ?: defValue
        override fun getFloat(key: String, defValue: Float) = values[key] as? Float ?: defValue
        override fun getBoolean(key: String, defValue: Boolean) = values[key] as? Boolean ?: defValue
        override fun contains(key: String) = values.containsKey(key)
        override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun edit(): SharedPreferences.Editor = Editor()
        private inner class Editor : SharedPreferences.Editor {
            private val pending = mutableMapOf<String, Any?>()
            private var clearAll = false
            override fun putString(key: String, value: String?) = apply { pending[key] = value }
            override fun putStringSet(key: String, values: MutableSet<String>?) = apply { pending[key] = values }
            override fun putInt(key: String, value: Int) = apply { pending[key] = value }
            override fun putLong(key: String, value: Long) = apply { pending[key] = value }
            override fun putFloat(key: String, value: Float) = apply { pending[key] = value }
            override fun putBoolean(key: String, value: Boolean) = apply { pending[key] = value }
            override fun remove(key: String) = apply { pending[key] = null }
            override fun clear() = apply { clearAll = true }
            override fun commit(): Boolean { apply(); return true }
            override fun apply() {
                if (clearAll) values.clear()
                pending.forEach { (key, value) -> if (value == null) values.remove(key) else values[key] = value }
            }
        }
    }
}
