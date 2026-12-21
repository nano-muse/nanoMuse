package io.github.nanomuse.ui.chat

/**
 * Clamps the floating speech-player capsule's vertical drag offset (in px,
 * relative to its resting bottom-end corner, negative moving upward) so it
 * stays inside the interactive area below the overlay top bar and above the
 * bottom chrome.
 *
 * Returns `0f` when the available interactive height is shorter than the
 * capsule plus its vertical margins, such as during an IME animation.
 */
internal fun clampSpeechPlayerCapsuleDragY(
    proposedY: Float,
    containerHeightPx: Float,
    capsuleHeightPx: Float,
    restBottomPx: Float,
    edgeMarginPx: Float,
    topObstructionPx: Float = 0f,
    bottomObstructionPx: Float = 0f,
): Float {
    if (capsuleHeightPx <= 0f || containerHeightPx <= 0f) return proposedY
    val restTop = containerHeightPx - restBottomPx - capsuleHeightPx
    val safeTop = topObstructionPx.coerceAtLeast(0f)
    val safeBottom = bottomObstructionPx.coerceAtLeast(0f)
    val minTop = safeTop + edgeMarginPx
    val maxTop = containerHeightPx - safeBottom - edgeMarginPx - capsuleHeightPx
    val minY = minTop - restTop
    val maxY = maxTop - restTop
    return if (minY <= maxY) proposedY.coerceIn(minY, maxY) else 0f
}
