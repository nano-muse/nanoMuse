package io.github.nanomuse.community

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateCheckTest {

    @Test
    fun `versions compare semver-ish`() {
        assertTrue(UpdateCheck.isNewer("0.1.35", "0.1.34"))
        assertFalse(UpdateCheck.isNewer("0.1.34", "0.1.34"))
        assertFalse(UpdateCheck.isNewer("0.1.33", "0.1.34"))
        assertTrue(UpdateCheck.isNewer("0.1.10", "0.1.9"))
        assertTrue(UpdateCheck.isNewer("0.2", "0.1.99"))
        assertTrue(UpdateCheck.isNewer("1.0.0", "0.9.9"))
        // The tag's v and a missing patch are no difference.
        assertFalse(UpdateCheck.isNewer("v0.1.34", "0.1.34"))
        assertFalse(UpdateCheck.isNewer("0.1.34.0", "0.1.34"))
        // A pre-release sits below the release it precedes.
        assertTrue(UpdateCheck.isNewer("0.1.35", "0.1.35-rc1"))
        assertFalse(UpdateCheck.isNewer("0.1.35-rc1", "0.1.35"))
        assertTrue(UpdateCheck.isNewer("0.1.35-rc1", "0.1.34"))
    }

    @Test
    fun `the download index is read newest first`() {
        val index = """
            {"repo":"nano-muse/nanoMuse","releases":[
              {"tag":"v0.1.35","name":"Turns+","published_at":"2026-10-05T00:00:00Z","assets":[{"name":"nanoMuse-0.1.35.apk","size":1}]},
              {"tag":"v0.1.34","name":"Turns","published_at":"2026-09-28T00:00:00Z","assets":[]}
            ]}
        """.trimIndent()
        assertEquals("0.1.35", UpdateCheck.parseIndex(index))
        assertNull(UpdateCheck.parseIndex("""{"repo":"x","releases":[]}"""))
        assertNull(UpdateCheck.parseIndex("""{"repo":"x"}"""))
        assertNull(UpdateCheck.parseIndex("<html>"))
        // An entry without a tag is skipped, not taken as empty.
        assertEquals("0.1.34", UpdateCheck.parseIndex("""{"releases":[{"name":"draft"},{"tag":"v0.1.34"}]}"""))
    }

    @Test
    fun `GitHub's latest release gives its tag`() {
        assertEquals("0.1.34", UpdateCheck.parseGitHubLatest("""{"tag_name":"v0.1.34","name":"Turns"}"""))
        assertNull(UpdateCheck.parseGitHubLatest("""{"message":"Not Found"}"""))
        assertNull(UpdateCheck.parseGitHubLatest(""))
    }

    @Test
    fun `tags are normalised`() {
        assertEquals("0.1.35", UpdateCheck.normalize(" v0.1.35\n"))
        assertEquals("0.1.35", UpdateCheck.normalize("V0.1.35"))
        assertEquals("0.1.35", UpdateCheck.normalize("0.1.35"))
    }

    @Test
    fun `index release picks ABI-matched mirror APK and sha256 sidecar`() {
        val index = """
            {"repo":"nano-muse/nanoMuse","releases":[
              {"tag":"v1.0.12","assets":[
                {"name":"nanoMuse-Desktop-1.0.12-mac-arm64.dmg","size":500},
                {"name":"nanoMuse-1.0.12-arm64.apk","size":40745701},
                {"name":"nanoMuse-1.0.12-arm64.apk.sha256","size":92}
              ]}
            ]}
        """.trimIndent()
        val rel = UpdateCheck.parseIndexRelease(index, supportedAbis = listOf("arm64-v8a"))!!
        assertEquals("1.0.12", rel.version)
        assertEquals("https://nanomuse.cn/dl/v1.0.12/nanoMuse-1.0.12-arm64.apk", rel.apkUrl)
        assertEquals("https://github.com/nano-muse/nanoMuse/releases/download/v1.0.12/nanoMuse-1.0.12-arm64.apk", rel.fallbackApkUrl)
        assertEquals("https://nanomuse.cn/dl/v1.0.12/nanoMuse-1.0.12-arm64.apk.sha256", rel.sha256Url)
        assertEquals(40745701L, rel.apkSize)
        assertEquals(
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            UpdateCheck.parseSha256Text("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef  nanoMuse-1.0.12-arm64.apk\n"),
        )
        assertNull(UpdateCheck.parseSha256Text("not-a-hash"))
    }

    @Test
    fun publisherChecksumMustMatchThisTargetEvenOnResume() {
        val name = "nanoMuse-1.0.12-arm64.apk"
        val url = "https://nanomuse.cn/dl/v1.0.12/$name"
        val backup = "https://example.invalid/$name"
        val asset = UpdateCheck.ReleaseAsset("1.0.12", url, backup, "$url.sha256", 3L)
        val file = java.io.File.createTempFile("release", ".apk")
        try {
            file.writeText("abc")
            val hash = com.openminis.app.data.PendingUpdateStore.sha256(file)
            assertNull(UpdateCheck.expectedDigest(asset) { null })
            assertNull(UpdateCheck.expectedDigest(asset) { "$hash  other.apk" })
            assertNull(UpdateCheck.expectedDigest(asset.copy(version = "1.0.13")) { hash })
            assertNull(UpdateCheck.expectedDigest(asset.copy(sha256Url = null)) { hash })
            assertNull(UpdateCheck.expectedDigest(asset.copy(sha256Url = "$url.old")) { hash })
            assertEquals(hash, UpdateCheck.expectedDigest(asset) {
                if (it == "$backup.sha256") "$hash  $name" else null
            })
            assertTrue(UpdateCheck.matchesRelease(file, asset, hash))
            assertFalse(UpdateCheck.matchesRelease(file, asset.copy(apkSize = 4), hash))
            file.writeText("xyz")
            assertFalse(UpdateCheck.matchesRelease(file, asset, hash))
        } finally {
            file.delete()
        }
    }
}
