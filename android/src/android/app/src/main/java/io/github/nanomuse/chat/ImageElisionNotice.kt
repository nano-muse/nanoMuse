package io.github.nanomuse.chat

import com.openminis.app.provider.ImageBudget

/**
 * When the request budget tells the person that older images were left out of a request (#1065).
 *
 * Since C9 a request keeps only the newest [ScreenshotBudget.MAX_SCREENSHOTS] screenshots, so
 * from the fifth step of a Hands run every request leaves an older screenshot out. That is
 * the plan working, not news: the model still gets a placeholder with the image's path, and
 * the person never sent those images. The notice therefore counts only the person's own
 * pictures, and each of them once per session. A long screen run stays quiet, and a photo
 * the person attached still gets one notice when it first has to go.
 */
class ImageElisionNotice {
    /** Per session: the pictures already reported there, so going back to a chat stays quiet too. */
    private val reported = HashMap<String?, HashSet<String>>()

    /**
     * How many of [dropped] are the person's own pictures left out for the first time in
     * [sessionId]; 0 means say nothing.
     *
     * @param dropped every image the request left out, with true for a tool-result screenshot.
     */
    @Synchronized
    fun newlyElided(sessionId: String?, dropped: List<Pair<ImageBudget.BudgetImage, Boolean>>): Int {
        var count = 0
        for ((image, screenshot) in dropped) {
            if (!screenshot && reported.getOrPut(sessionId) { HashSet() }.add(keyOf(image))) count++
        }
        return count
    }

    /**
     * The same picture across requests: its file when it has one (history read again from
     * disk gets new byte arrays), else the bytes in memory, as [ImageBudget.ImagePartId] does.
     */
    private fun keyOf(image: ImageBudget.BudgetImage): String =
        image.linuxPath ?: "mem:${ImageBudget.ImagePartId.of(image.data).identityHash}"
}
