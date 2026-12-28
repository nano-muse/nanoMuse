package com.openminis.app.speech

import android.content.Context
import android.media.AudioAttributes
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.Locale
import java.util.UUID

/**
 * Manages Android TextToSpeech engine for reading assistant responses aloud.
 * Supports en-US and zh-CN with automatic language detection.
 */
class TextToSpeechManager : TextToSpeech.OnInitListener {

    companion object {
        private const val TAG = "TextToSpeech"

        /**
         * [T-android-tts-silent-blackhole] Upper bound on waiting for the
         * engine to bind. Generous because low-end devices cold-start their
         * TTS service; a device with NO engine may never call onInit, and this
         * is what turns that into a detectable failure instead of a hang.
         */
        const val INIT_TIMEOUT_MS = 4_000L
        private val HAN_REGEX = Regex("[\\u4e00-\\u9fff\\u3400-\\u4dbf]")
        // [T-android-tts-intranumber-guard] The sentence-boundary set moved to
        // SpeechSentenceSplitter.SENTENCE_ENDERS — a single source of truth
        // shared with ReadAloudPlayer, so the two TTS paths can't drift.
    }

    // @Volatile: written on the binder thread in onInit / nulled on main in
    // shutdown(), and read from both — the posted pre-init replay relies on
    // seeing a torn-down engine rather than a stale non-null.
    @Volatile
    private var tts: TextToSpeech? = null
    @Volatile
    var isInitialized = false
        private set

    /**
     * [T-android-tts-silent-blackhole] True when the engine reported ERROR at
     * init — typically a device with no functional TTS engine installed
     * (common on Chinese ROMs without Google TTS, e.g. ColorOS). Callers can
     * use this + [awaitReady] to distinguish "not ready YET" from "will never
     * speak", instead of silently dropping text.
     */
    var initFailed = false
        private set

    /**
     * Resolves once [onInit] runs: true on SUCCESS, false on ERROR. Engine
     * binding is asynchronous, so the first utterances can easily arrive
     * before this settles — see [preInitQueue].
     */
    private val initResult = kotlinx.coroutines.CompletableDeferred<Boolean>()

    /**
     * [T-android-tts-silent-blackhole] Utterances that arrived before init
     * settled. `speak()` used to DROP text whenever `!isInitialized` — since
     * init is async, the very first utterance after construction was silently
     * lost (LazyReadAloudPlayer constructs the engine on first tap, so the
     * first Read Aloud tap spoke nothing on every device). Buffered here and
     * replayed in order from [onInit] instead. Guarded by [queueLock];
     * `onInit` may arrive on a binder thread.
     */
    private val preInitQueue = mutableListOf<String>()
    private val queueLock = Any()

    private val _isSpeaking = MutableStateFlow(false)
    val isSpeaking: StateFlow<Boolean> = _isSpeaking.asStateFlow()

    /** #951: non-null when the most recent utterance failed synchronously or via UtteranceProgressListener.onError. */
    @Volatile
    var lastUtteranceErrorCode: Int? = null
        private set

    /** Active utterance IDs in flight; stale callbacks from flushed/previous utterances are ignored. */
    private val activeUtteranceIds: MutableSet<String> =
        java.util.Collections.synchronizedSet(mutableSetOf())

    private var isPaused = false
    private var pendingTexts = mutableListOf<String>()
    private var pausedAtIndex = 0

    /**
     * Rolling buffer of partial-streaming text that hasn't hit a sentence
     * boundary yet. Cleared by [flush] or [stop]. See [appendText].
     */
    private val sentenceBuffer = StringBuilder()

    var speechRate: Float = 1.0f
        set(value) {
            field = value.coerceIn(0.1f, 3.0f)
            tts?.setSpeechRate(field)
        }

    var speechPitch: Float = 1.0f
        set(value) {
            field = value.coerceIn(0.5f, 2.0f)
            tts?.setPitch(field)
        }

    var speechVolume: Float = 1.0f
        set(value) {
            field = value.coerceIn(0f, 1f)
        }

    /**
     * Initializes the TTS engine. Must be called before speaking.
     */
    fun init(context: Context) {
        tts = TextToSpeech(context.applicationContext, this)
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            tts?.apply {
                // #951: explicit media/speech audio attributes so OEM ROMs route system TTS cleanly.
                setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build(),
                )
                setSpeechRate(speechRate)
                setPitch(speechPitch)
                setLanguageWithFallback(Locale.getDefault())
                setOnUtteranceProgressListener(createProgressListener())
            }
            // Publish readiness only AFTER listener, audio attributes and language are installed.
            isInitialized = true
            Log.d(TAG, "TTS initialized successfully")
            // Replay whatever arrived while the engine was binding, in order.
            val queued = synchronized(queueLock) {
                val copy = preInitQueue.toList()
                preInitQueue.clear()
                copy
            }
            // [T-android-tts-init-thread] Post the replay to the MAIN thread.
            //
            // onInit arrives on a binder thread. speakQueued touches
            // pendingTexts (a plain MutableList that speak()/stop()/the
            // progress listener also mutate) and `tts` (which shutdown()
            // nulls), with no happens-before against any of them. Disposing the
            // ChatScreen inside the ~4 s init window — rotate the device, or
            // navigate away right after enabling read-replies — therefore
            // raced a ConcurrentModificationException on pendingTexts, or a
            // speak() against an already shut-down engine. Same lifecycle shape
            // as the VAD SIGSEGV fixed in 91c7b2944.
            //
            // Re-check liveness inside the post: shutdown() can land between
            // the binder callback and the main-thread turn.
            if (queued.isNotEmpty()) {
                Handler(Looper.getMainLooper()).post {
                    if (tts != null && isInitialized) {
                        for (text in queued) speakQueued(text)
                    } else {
                        Log.d(TAG, "pre-init replay dropped — engine shut down during init")
                    }
                }
            }
        } else {
            initFailed = true
            synchronized(queueLock) { preInitQueue.clear() }
            _isSpeaking.value = false
            Log.e(TAG, "TTS initialization failed with status: $status")
        }
        initResult.complete(status == TextToSpeech.SUCCESS)
    }

    /**
     * [T-android-tts-silent-blackhole] Suspend until init settles (bounded by
     * [timeoutMs] — a device with no engine may never call [onInit] at all).
     * @return true when the engine is usable.
     */
    suspend fun awaitReady(timeoutMs: Long = INIT_TIMEOUT_MS): Boolean {
        if (isInitialized) return true
        if (initFailed) return false
        return kotlinx.coroutines.withTimeoutOrNull(timeoutMs) { initResult.await() } ?: false
    }

    /**
     * Speaks text immediately, interrupting any ongoing speech (QUEUE_FLUSH).
     * Automatically detects language from text content.
     */
    fun speak(text: String) {
        if (text.isBlank()) return
        if (!isInitialized) {
            // [T-android-tts-silent-blackhole] Engine still binding (or dead).
            // Buffer instead of dropping; onInit replays in order. On a failed
            // init the queue is discarded there — nothing can ever speak it.
            if (!initFailed) {
                synchronized(queueLock) {
                    preInitQueue.clear() // speak() semantics: flush what came before
                    preInitQueue.add(text)
                }
                _isSpeaking.value = true
            }
            return
        }

        isPaused = false
        pendingTexts.clear()
        pendingTexts.add(text)
        pausedAtIndex = 0
        sentenceBuffer.setLength(0)

        autoDetectAndSetLanguage(text)

        val params = buildSpeechParams()
        val uid = generateUtteranceId()
        activeUtteranceIds.clear()
        activeUtteranceIds.add(uid)
        lastUtteranceErrorCode = null
        // #951: publish _isSpeaking BEFORE tts.speak() so a fast binder onDone/onError cannot be overwritten back to true.
        _isSpeaking.value = true
        // [T-android-tts-rom-compat] speak() returns ERROR synchronously when
        // the engine rejects the request (missing language data, engine died —
        // both real on OEM/AOSP engines without Google TTS). The result used
        // to be discarded, so isSpeaking stayed true with NO utterance in
        // flight and no progress callback ever coming — ReadAloudPlayer's
        // completion poll then spun forever and the whole read-aloud queue
        // wedged for the rest of the process.
        val rc = tts?.speak(text, TextToSpeech.QUEUE_FLUSH, params, uid) ?: TextToSpeech.ERROR
        if (rc != TextToSpeech.SUCCESS) {
            Log.w(TAG, "speak rejected by engine (rc=$rc len=${text.length})")
            activeUtteranceIds.remove(uid)
            lastUtteranceErrorCode = rc
            _isSpeaking.value = false
            return
        }
    }

    /**
     * Adds text to the speech queue without interrupting (QUEUE_ADD).
     */
    fun speakQueued(text: String) {
        if (text.isBlank()) return
        if (!isInitialized) {
            // [T-android-tts-diag] A field report of "read replies is on but
            // nothing is spoken" could not be diagnosed from the log: this
            // path emitted nothing at all, so whether text ever reached the
            // engine was unknowable. Queued-before-init is the one silent
            // outcome that looks identical to success from the caller's side.
            Log.i(TAG, "speakQueued deferred (init pending) len=${text.length} initFailed=$initFailed")
            if (!initFailed) {
                synchronized(queueLock) { preInitQueue.add(text) }
                _isSpeaking.value = true
            }
            return
        }
        Log.i(TAG, "speakQueued len=${text.length}")

        pendingTexts.add(text)
        autoDetectAndSetLanguage(text)

        val params = buildSpeechParams()
        val uid = generateUtteranceId()
        val hadActive = activeUtteranceIds.isNotEmpty()
        activeUtteranceIds.add(uid)
        lastUtteranceErrorCode = null
        _isSpeaking.value = true
        // [T-android-tts-rom-compat] Same rejected-enqueue guard as speak().
        val rc = tts?.speak(text, TextToSpeech.QUEUE_ADD, params, uid) ?: TextToSpeech.ERROR
        if (rc != TextToSpeech.SUCCESS) {
            Log.w(TAG, "speakQueued rejected by engine (rc=$rc len=${text.length})")
            activeUtteranceIds.remove(uid)
            if (pendingTexts.isNotEmpty()) pendingTexts.removeAt(pendingTexts.lastIndex)
            lastUtteranceErrorCode = rc
            // Only clear the flag when nothing else is in flight — a QUEUE_ADD
            // rejection must not mark an ongoing earlier utterance as done.
            if (!hadActive && activeUtteranceIds.isEmpty()) _isSpeaking.value = false
            return
        }
    }

    /**
     * Feed a chunk of streaming AI output. Any complete sentences the chunk
     * produces (boundary characters: `。！？.!?\n` — same set as iOS
     * `extractNewSentences` in AIChatViewModel) are immediately enqueued for
     * TTS via [speakQueued], so the first sentence starts speaking the moment
     * its terminator arrives instead of waiting for the full response.
     *
     * Incomplete tail text stays in [sentenceBuffer] until the next call, or
     * until [flush] runs at stream end.
     *
     * Safe to call before [init]/onInit — chunks are still split; the TTS
     * engine simply drops them if not yet ready (speakQueued guards).
     */
    fun appendText(chunk: String) {
        if (chunk.isEmpty()) return
        sentenceBuffer.append(chunk)
        val sentences = extractCompleteSentences(sentenceBuffer)
        if (sentences.isEmpty()) return
        for (sentence in sentences) {
            speakQueued(sentence)
        }
    }

    /**
     * Emit the remaining buffered tail (a sentence fragment with no trailing
     * punctuation) as a final utterance. Call at the end of a streaming
     * response. Mirrors iOS's post-stream "flush remaining speech" logic.
     */
    fun flush() {
        if (sentenceBuffer.isEmpty()) return
        val tail = sentenceBuffer.toString().trim()
        sentenceBuffer.setLength(0)
        if (tail.isNotEmpty()) {
            speakQueued(tail)
        }
    }

    /**
     * [T-android-tts-intranumber-guard] Delegates to the shared
     * [SpeechSentenceSplitter] so this path and [ReadAloudPlayer] apply the same
     * terminator set AND the same intra-number guards ("3.14" is never cut into
     * "3." + "14").
     */
    private fun extractCompleteSentences(buffer: StringBuilder): List<String> =
        SpeechSentenceSplitter.extractCompleteSentences(buffer)

    /**
     * Stops all speech immediately.
     */
    fun stop() {
        // nanoMuse: pending speech is cleared below even while the system engine is binding.
        activeUtteranceIds.clear()
        lastUtteranceErrorCode = null
        if (isInitialized) tts?.stop()
        isPaused = false
        pendingTexts.clear()
        pausedAtIndex = 0
        sentenceBuffer.setLength(0)
        // A stop while the engine is still binding must also drop the buffered
        // utterances, or they'd blurt out the moment onInit lands.
        synchronized(queueLock) { preInitQueue.clear() }
        _isSpeaking.value = false
    }

    /**
     * Toggles pause/resume. Since Android TTS doesn't natively support pause,
     * this stops playback and tracks position for manual resume.
     */
    fun togglePause() {
        if (isPaused) {
            // Resume: replay remaining texts from where we paused
            isPaused = false
            if (pausedAtIndex < pendingTexts.size) {
                val remaining = pendingTexts.subList(pausedAtIndex, pendingTexts.size).toList()
                activeUtteranceIds.clear()
                lastUtteranceErrorCode = null
                _isSpeaking.value = true
                var queuedAny = false
                remaining.forEachIndexed { index, text ->
                    autoDetectAndSetLanguage(text)
                    val params = buildSpeechParams()
                    val queueMode = if (index == 0) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
                    val uid = generateUtteranceId()
                    activeUtteranceIds.add(uid)
                    val rc = tts?.speak(text, queueMode, params, uid) ?: TextToSpeech.ERROR
                    if (rc == TextToSpeech.SUCCESS) {
                        queuedAny = true
                    } else {
                        activeUtteranceIds.remove(uid)
                        lastUtteranceErrorCode = rc
                    }
                }
                if (!queuedAny) _isSpeaking.value = false
            }
        } else {
            // Pause: stop and mark position
            isPaused = true
            activeUtteranceIds.clear()
            tts?.stop()
            _isSpeaking.value = false
        }
    }

    /**
     * Sets the TTS language explicitly.
     */
    fun setLanguage(locale: Locale) {
        if (!isInitialized) return
        val result = tts?.setLanguage(locale)
        if (result == TextToSpeech.LANG_MISSING_DATA || result == TextToSpeech.LANG_NOT_SUPPORTED) {
            Log.w(TAG, "Language not supported: ${locale.toLanguageTag()}")
        } else {
            Log.d(TAG, "Language set to: ${locale.toLanguageTag()}")
        }
    }

    /**
     * Cleans up the TTS engine. Must be called when no longer needed.
     */
    fun shutdown() {
        stop()
        tts?.shutdown()
        tts = null
        isInitialized = false
        Log.d(TAG, "TTS shut down")
    }

    /**
     * Detects if text contains Han characters and sets language accordingly.
     */
    /**
     * [T-android-system-voice-catalog] Engine voice name to speak with; null =
     * auto (per-utterance language detection below). Set per utterance by
     * ReadAloudPlayer from the capsule's picked system voice. When the named
     * voice exists it wins over language auto-detection — same as iOS, where a
     * picked voice is used regardless of the reply's language.
     */
    @Volatile
    var preferredVoiceName: String? = null

    private fun autoDetectAndSetLanguage(text: String) {
        preferredVoiceName?.let { wanted ->
            val v = runCatching { tts?.voices?.firstOrNull { it.name == wanted } }.getOrNull()
            if (v != null) {
                val rc = tts?.setVoice(v)
                if (rc == TextToSpeech.SUCCESS) return
                Log.w(TAG, "setVoice($wanted) rejected (rc=$rc) — falling back to auto language")
            } else {
                Log.w(TAG, "preferred voice '$wanted' not found on this engine — falling back to auto language")
            }
        }
        val primary = if (HAN_REGEX.containsMatchIn(text)) {
            Locale.SIMPLIFIED_CHINESE
        } else {
            Locale.US
        }
        setLanguageWithFallback(primary)
    }

    /** #951: check setLanguage() return code and walk clean fallbacks instead of silently speaking nothing. */
    private fun setLanguageWithFallback(primary: Locale) {
        val engine = tts ?: return
        val candidates = buildList {
            add(primary)
            if (primary.language == Locale.CHINESE.language) {
                add(Locale.CHINESE)
                add(Locale.TRADITIONAL_CHINESE)
            }
            add(Locale.getDefault())
            add(Locale.US)
            add(Locale.ENGLISH)
        }.distinct()
        for (loc in candidates) {
            val rc = runCatching { engine.setLanguage(loc) }.getOrDefault(TextToSpeech.LANG_NOT_SUPPORTED)
            if (rc != TextToSpeech.LANG_MISSING_DATA && rc != TextToSpeech.LANG_NOT_SUPPORTED && rc != TextToSpeech.ERROR) {
                return
            }
        }
        // Final fallback: pick any locally installed voice on OEM engines that reject generic locales.
        val installed = runCatching {
            engine.voices?.firstOrNull { !it.isNetworkConnectionRequired } ?: engine.voices?.firstOrNull()
        }.getOrNull()
        if (installed != null) {
            runCatching { engine.setVoice(installed) }
            Log.i(TAG, "fell back to installed voice '${installed.name}' (${installed.locale})")
        } else {
            Log.w(TAG, "no supported TTS language/voice found for primary=${primary.toLanguageTag()}")
        }
    }

    private fun buildSpeechParams(): android.os.Bundle {
        return android.os.Bundle().apply {
            putFloat(TextToSpeech.Engine.KEY_PARAM_VOLUME, speechVolume)
        }
    }

    private fun generateUtteranceId(): String = UUID.randomUUID().toString()

    private fun createProgressListener(): UtteranceProgressListener =
        object : UtteranceProgressListener() {

            override fun onStart(utteranceId: String?) {
                if (utteranceId != null && utteranceId !in activeUtteranceIds) return
                _isSpeaking.value = true
            }

            override fun onDone(utteranceId: String?) {
                if (utteranceId != null && !activeUtteranceIds.remove(utteranceId)) return
                // [T-android-tts-init-thread] Progress callbacks arrive on a
                // binder thread. This used to bump pausedAtIndex and read
                // pendingTexts.size straight from there, while togglePause()
                // takes a subList VIEW of that same list on main — a
                // concurrent stop() clearing it makes the view throw. Confine
                // both to the main thread so pendingTexts/pausedAtIndex have a
                // single owner.
                Handler(Looper.getMainLooper()).post {
                    pausedAtIndex++
                    // Only mark as not speaking if nothing else is queued or in flight
                    if (pausedAtIndex >= pendingTexts.size && activeUtteranceIds.isEmpty()) {
                        _isSpeaking.value = false
                    }
                }
            }

            @Deprecated("Deprecated in API level 21")
            override fun onError(utteranceId: String?) {
                if (utteranceId != null && !activeUtteranceIds.remove(utteranceId)) return
                Log.e(TAG, "TTS error for utterance: $utteranceId")
                lastUtteranceErrorCode = TextToSpeech.ERROR
                if (activeUtteranceIds.isEmpty()) _isSpeaking.value = false
            }

            override fun onError(utteranceId: String?, errorCode: Int) {
                if (utteranceId != null && !activeUtteranceIds.remove(utteranceId)) return
                Log.e(TAG, "TTS error for utterance $utteranceId, code: $errorCode")
                lastUtteranceErrorCode = errorCode
                if (activeUtteranceIds.isEmpty()) _isSpeaking.value = false
            }
        }
}
