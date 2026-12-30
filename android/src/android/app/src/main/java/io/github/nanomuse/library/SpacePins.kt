package io.github.nanomuse.library

import org.json.JSONArray
import org.json.JSONObject

/** Keep insertion order across restarts, independently of the Library scan limit. */
object SpacePins {
    fun key(account: String) = "space_pins.$account"

    /** Only the local chats transferred into this account take their sidebar pins with them. */
    fun inherit(existing: String?, local: String, transferred: Set<String>): String =
        encode((decode(existing) + decode(local).filter { it.sessionId in transferred }).distinct())

    fun decode(raw: String?): List<SpaceId> {
        val items = runCatching { JSONArray(raw ?: return emptyList()) }.getOrNull() ?: return emptyList()
        return (0 until items.length()).mapNotNull { i ->
            val entry = items.optJSONObject(i) ?: return@mapNotNull null
            val sid = entry.opt("sessionId") as? String ?: return@mapNotNull null
            val name = entry.opt("name") as? String ?: return@mapNotNull null
            SpaceId(sid, name).takeIf { it.valid }
        }.distinct()
    }

    fun encode(pins: List<SpaceId>): String = JSONArray().apply {
        for (id in pins) put(JSONObject().put("sessionId", id.sessionId).put("name", id.name))
    }.toString()
}
