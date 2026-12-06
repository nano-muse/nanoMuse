package io.github.nanomuse.community

import okhttp3.OkHttpClient
import okhttp3.Request
import java.util.concurrent.TimeUnit

internal class AnnouncementFetch(
    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .callTimeout(12, TimeUnit.SECONDS)
        .followRedirects(false)
        .followSslRedirects(false)
        .build(),
) {
    fun get(relay: String): Pair<String, AnnouncementFeed> {
        // A separate public client cannot attach the signed-in account's Authorization header.
        val request = Request.Builder().url("${relay.trimEnd('/')}/v1/announcements").get().build()
        return http.newCall(request).execute().use { response ->
            check(response.isSuccessful)
            val body = checkNotNull(response.body)
            check(body.contentLength() <= AnnouncementParser.MAX_BYTES)
            val raw = body.byteStream().use { stream ->
                // Limit decompressed bytes as well as Content-Length.
                val output = java.io.ByteArrayOutputStream()
                val chunk = ByteArray(8192)
                while (true) {
                    val count = stream.read(chunk)
                    if (count < 0) break
                    check(output.size() + count <= AnnouncementParser.MAX_BYTES)
                    output.write(chunk, 0, count)
                }
                output.toString(Charsets.UTF_8.name())
            }
            raw to AnnouncementParser.parse(raw)
        }
    }
}
