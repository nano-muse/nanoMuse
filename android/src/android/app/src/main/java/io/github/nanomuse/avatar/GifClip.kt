package io.github.nanomuse.avatar

import java.io.InputStream

/**
 * Pure GIF87a / GIF89a header and block inspector for [OwnClip].
 *
 * Reads block framing sequentially without decompressing LZW pixels, so oversized,
 * overlong, static (single-frame), bomb-dimension or truncated GIFs are rejected
 * before touching disk or allocating frame buffers.
 */
internal object GifClip {
    const val MIME = "image/gif"
    const val MAX_DIMENSION = 4096
    const val MAX_FRAMES = 1000
    const val DEFAULT_FRAME_DELAY_MS = 100L

    data class Screen(val width: Int, val height: Int)

    sealed class Inspection {
        data class Animated(
            val width: Int,
            val height: Int,
            val frameCount: Int,
            val durationMs: Long,
            val bytes: Long,
        ) : Inspection()

        data class Static(val width: Int, val height: Int) : Inspection()
        data object TooLarge : Inspection()
        data object Invalid : Inspection()
    }

    fun isGifMagic(header: ByteArray, length: Int = header.size): Boolean {
        if (length < 6) return false
        return header[0] == 'G'.code.toByte() &&
            header[1] == 'I'.code.toByte() &&
            header[2] == 'F'.code.toByte() &&
            header[3] == '8'.code.toByte() &&
            (header[4] == '7'.code.toByte() || header[4] == '9'.code.toByte()) &&
            header[5] == 'a'.code.toByte()
    }

    /** Matches browser, Skia/AnimatedImageDrawable and Apple ImageIO GIF delay normalization. */
    fun normalizedDelayMs(delayCentiseconds: Int): Long {
        val rawMs = delayCentiseconds.toLong() * 10L
        return if (rawMs <= 10L) DEFAULT_FRAME_DELAY_MS else rawMs
    }

    /** Reads only the 13-byte header + logical screen descriptor. */
    fun readScreen(input: InputStream): Screen? {
        val head = ByteArray(13)
        if (readFully(input, head) < 13) return null
        if (!isGifMagic(head, 6)) return null
        val width = u16le(head[6], head[7])
        val height = u16le(head[8], head[9])
        if (width !in 1..MAX_DIMENSION || height !in 1..MAX_DIMENSION) return null
        return Screen(width, height)
    }

    /** Android 8's Movie expands indexed frames in memory. Bound that work before decoding,
     * including when a previously installed clip is opened again. */
    fun inspectForMovie(input: InputStream): Inspection.Animated? {
        val info = inspect(input) as? Inspection.Animated ?: return null
        if (info.frameCount > MAX_FRAMES || maxOf(info.width, info.height) > 2048) return null
        val pixels = info.width.toLong() * info.height * info.frameCount
        return info.takeIf { pixels <= 32L * 1024 * 1024 }
    }

    /**
     * Inspects a GIF stream up to [maxBytes]. Stops immediately once the byte limit is
     * exceeded or the frame count exceeds [MAX_FRAMES].
     */
    fun inspect(input: InputStream, maxBytes: Long = OwnClip.MAX_BYTES): Inspection {
        val reader = BoundedReader(input, maxBytes)
        // A non-GIF is a format error even if the byte limit cuts off the screen descriptor.
        val signature = ByteArray(6)
        if (!reader.readExact(signature, signature.size)) {
            return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
        }
        if (!isGifMagic(signature)) return Inspection.Invalid

        val screen = ByteArray(7)
        if (!reader.readExact(screen, screen.size)) {
            return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
        }
        val width = u16le(screen[0], screen[1])
        val height = u16le(screen[2], screen[3])
        if (width !in 1..MAX_DIMENSION || height !in 1..MAX_DIMENSION) return Inspection.Invalid

        val screenPacked = screen[4].toInt() and 0xFF
        if ((screenPacked and 0x80) != 0) {
            val gctBytes = 3 * (1 shl ((screenPacked and 0x07) + 1))
            if (!reader.skipExact(gctBytes)) {
                return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
            }
        }

        var frameCount = 0
        var durationMs = 0L
        var hasPendingGce = false
        var pendingDelayCs = 0
        val imgDesc = ByteArray(9)
        val gceBody = ByteArray(4)

        while (true) {
            val introducer = reader.readByte()
            if (reader.tooLarge) return Inspection.TooLarge
            if (introducer < 0 || introducer == 0x3B) break
            if (introducer == 0x00) continue

            when (introducer) {
                0x21 -> {
                    val label = reader.readByte()
                    if (label < 0) return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                    if (label == 0xF9) {
                        val size = reader.readByte()
                        if (size < 0) return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                        if (size == 4) {
                            if (!reader.readExact(gceBody, 4)) {
                                return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                            }
                            pendingDelayCs = u16le(gceBody[1], gceBody[2])
                            hasPendingGce = true
                            if (!reader.skipSubBlocks()) {
                                return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                            }
                        } else if (size > 0) {
                            if (!reader.skipExact(size) || !reader.skipSubBlocks()) {
                                return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                            }
                        }
                    } else {
                        if (!reader.skipSubBlocks()) {
                            return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                        }
                    }
                }

                0x2C -> {
                    if (!reader.readExact(imgDesc, 9)) {
                        return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                    }
                    val imgW = u16le(imgDesc[4], imgDesc[5])
                    val imgH = u16le(imgDesc[6], imgDesc[7])
                    if (imgW !in 1..width || imgH !in 1..height) return Inspection.Invalid

                    val imgPacked = imgDesc[8].toInt() and 0xFF
                    if ((imgPacked and 0x80) != 0) {
                        val lctBytes = 3 * (1 shl ((imgPacked and 0x07) + 1))
                        if (!reader.skipExact(lctBytes)) {
                            return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                        }
                    }

                    val lzwMinCodeSize = reader.readByte()
                    if (lzwMinCodeSize < 0) {
                        return if (reader.tooLarge) Inspection.TooLarge else Inspection.Invalid
                    }
                    if (lzwMinCodeSize !in 2..11) return Inspection.Invalid

                    val hadData = reader.skipSubBlocksRequireNonEmpty()
                    if (reader.tooLarge) return Inspection.TooLarge
                    if (!hadData) return Inspection.Invalid

                    frameCount += 1
                    durationMs += if (hasPendingGce) normalizedDelayMs(pendingDelayCs) else DEFAULT_FRAME_DELAY_MS
                    hasPendingGce = false
                    pendingDelayCs = 0

                    if (frameCount > MAX_FRAMES) {
                        val overMaxMs = maxOf(durationMs, (OwnClip.MAX_SECONDS + 1) * 1000L)
                        return Inspection.Animated(width, height, frameCount, overMaxMs, reader.bytesRead)
                    }
                }

                else -> return Inspection.Invalid
            }
        }

        if (reader.tooLarge) return Inspection.TooLarge
        if (frameCount == 0) return Inspection.Invalid
        if (frameCount < 2) return Inspection.Static(width, height)
        return Inspection.Animated(width, height, frameCount, durationMs, reader.bytesRead)
    }

    internal fun readFully(input: InputStream, dst: ByteArray, len: Int = dst.size): Int {
        var total = 0
        while (total < len) {
            val n = input.read(dst, total, len - total)
            if (n < 0) break
            total += n
        }
        return total
    }

    private fun u16le(lo: Byte, hi: Byte): Int = (lo.toInt() and 0xFF) or ((hi.toInt() and 0xFF) shl 8)

    private class BoundedReader(private val input: InputStream, private val limit: Long) {
        var bytesRead: Long = 0L
            private set
        var tooLarge: Boolean = false
            private set

        private val buf = ByteArray(8192)
        private var pos = 0
        private var end = 0

        private fun refill(): Boolean {
            if (tooLarge) return false
            val remaining = limit - bytesRead
            if (remaining <= 0L) {
                val extra = input.read()
                if (extra >= 0) {
                    tooLarge = true
                }
                return false
            }
            val want = minOf(buf.size.toLong(), remaining).toInt()
            val n = input.read(buf, 0, want)
            if (n <= 0) return false
            bytesRead += n
            pos = 0
            end = n
            return true
        }

        fun readByte(): Int {
            if (pos >= end && !refill()) return -1
            return buf[pos++].toInt() and 0xFF
        }

        fun readExact(dst: ByteArray, len: Int): Boolean {
            var offset = 0
            while (offset < len) {
                if (pos >= end && !refill()) return false
                val take = minOf(len - offset, end - pos)
                System.arraycopy(buf, pos, dst, offset, take)
                pos += take
                offset += take
            }
            return true
        }

        fun skipExact(len: Int): Boolean {
            var left = len
            while (left > 0) {
                if (pos >= end && !refill()) return false
                val take = minOf(left, end - pos)
                pos += take
                left -= take
            }
            return true
        }

        fun skipSubBlocks(): Boolean {
            while (true) {
                val sz = readByte()
                if (sz < 0) return false
                if (sz == 0) return true
                if (!skipExact(sz)) return false
            }
        }

        fun skipSubBlocksRequireNonEmpty(): Boolean {
            var hadAny = false
            while (true) {
                val sz = readByte()
                if (sz < 0) return false
                if (sz == 0) return hadAny
                hadAny = true
                if (!skipExact(sz)) return false
            }
        }
    }
}
