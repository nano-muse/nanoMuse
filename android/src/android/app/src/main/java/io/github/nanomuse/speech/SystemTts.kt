package io.github.nanomuse.speech

import android.content.Context
import android.content.Intent
import android.speech.tts.TextToSpeech
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.openminis.app.R
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** Enumerate visible services without binding a second engine or starting speech. */
internal object SystemTts {
    @Suppress("DEPRECATION")
    fun engines(context: Context): List<String>? = try {
        context.packageManager
            .queryIntentServices(Intent(TextToSpeech.Engine.INTENT_ACTION_TTS_SERVICE), 0)
            .mapNotNull { it.serviceInfo?.packageName }
            .distinct()
    } catch (_: RuntimeException) {
        null // A failed package query is not evidence that there is no engine.
    }

    fun status(ready: Boolean, engines: List<String>?, text: (Int) -> String): JSONObject =
        JSONObject().put("ready", ready).put("available_engines", JSONArray(engines.orEmpty())).apply {
            if (!ready) {
                val reason = when {
                    engines == null -> "probe_failed"
                    engines.isEmpty() -> "no_engine"
                    else -> "engine_not_ready"
                }
                put("reason", reason)
                put("message", text(if (reason == "no_engine") R.string.nm_tts_missing else R.string.nm_tts_not_ready))
            }
        }
}

/** Refresh after the user returns from device settings. Provider voices are independent. */
@Composable
internal fun missingSystemVoiceHint(): String? {
    val context = LocalContext.current
    val owner = LocalLifecycleOwner.current
    var missing by remember(context) { mutableStateOf(false) }
    LaunchedEffect(context, owner) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            missing = withContext(Dispatchers.IO) { SystemTts.engines(context)?.isEmpty() == true }
        }
    }
    return if (missing) stringResource(R.string.nm_tts_missing) else null
}
