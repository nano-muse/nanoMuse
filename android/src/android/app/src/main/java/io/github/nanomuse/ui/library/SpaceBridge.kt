package io.github.nanomuse.ui.library

import android.net.Uri
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import com.openminis.app.ui.preview.WebViewHolder
import io.github.nanomuse.library.SpaceDocument
import io.github.nanomuse.library.SpaceFiles
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.UUID

/** Attach only to a fresh space preview, before WebViewHolder starts its first load. */
internal fun installSpaceBridge(
    holder: WebViewHolder,
    files: SpaceFiles,
    scope: CoroutineScope,
    visible: suspend () -> Boolean,
) {
    // addJavascriptInterface cannot distinguish a child frame from the space.
    if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) ||
        !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) return

    val token = UUID.randomUUID().toString()
    val serial = Mutex()
    val origins = setOf("file://")
    val web = holder.webView
    var document = SpaceDocument()
    holder.onDocumentChange = {
        document.retire()
        document = SpaceDocument()
    }
    WebViewCompat.addWebMessageListener(web, "nmSpaceMessages", origins) { view, message, _, main, reply ->
        if (message.type != WebMessageCompat.TYPE_STRING) return@addWebMessageListener
        val data = message.data ?: return@addWebMessageListener
        if (!data.startsWith("$token:")) return@addWebMessageListener
        val start = token.length + 1
        val end = data.indexOf(':', start)
        if (end < start || end - start > 16) return@addWebMessageListener
        val request = data.substring(start, end).toLongOrNull() ?: return@addWebMessageListener
        val url = view.url?.let(Uri::parse)
        if (!files.accepts(main, url?.scheme, url?.authority, url?.path)) {
            reply.postMessage("$request:error:unavailable")
            return@addWebMessageListener
        }
        val source = document
        scope.launch {
            val result = serial.withLock {
                if (document !== source) return@launch
                withContext(Dispatchers.IO) {
                    try {
                        if (!visible()) throw SpaceFiles.Failure("unavailable")
                        if (data.length - end > SpaceFiles.STATE_LIMIT + 70) throw SpaceFiles.Failure("too_large")
                        "ok:" + files.handle(data.substring(end + 1), source)
                    } catch (e: SpaceFiles.Failure) {
                        "error:${e.code}"
                    } catch (_: Exception) {
                        "error:unavailable"
                    }
                }
            }
            // The reply proxy belongs to the initiating document, even after navigation.
            if (document === source) reply.postMessage("$request:$result")
        }
    }
    WebViewCompat.addDocumentStartJavaScript(web, spaceScript(files.page.path, token), origins)
}

internal fun spaceScript(path: String, token: String) = """
    (() => {
      if (self !== top || location.protocol !== 'file:' || location.host ||
          decodeURIComponent(location.pathname) !== ${JSONObject.quote(path)}) return;
      const port = window.nmSpaceMessages, send = port.postMessage.bind(port);
      const pending = new Map();
      let sequence = 0;
      port.onmessage = ({data}) => {
        const end = data.indexOf(':'), id = data.slice(0, end);
        const call = pending.get(id);
        if (!call) return;
        pending.delete(id);
        const result = data.slice(end + 1);
        if (result.startsWith('ok:')) call.resolve(result.slice(3));
        else call.reject(new Error(result.slice(6)));
      };
      const request = body => new Promise((resolve, reject) => {
        const id = String(++sequence);
        pending.set(id, {resolve, reject});
        try { send('$token:' + id + ':' + body); }
        catch (error) { pending.delete(id); reject(error); }
      });
      function json(key, value) {
        if (['undefined', 'function', 'symbol', 'bigint'].includes(typeof value) ||
            (typeof value === 'number' && !Number.isFinite(value))) throw new TypeError('invalid_json');
        return value;
      }
      let revision = 'missing';
      window.nanoMuseSpace = Object.freeze({
        async getState() {
          const reply = await request('get');
          const split = reply.indexOf(':');
          const value = JSON.parse(reply.slice(split + 1));
          revision = reply.slice(0, split);
          return value;
        },
        async setState(value) {
          const text = JSON.stringify(value, json);
          if (text.length > 1048576) throw new RangeError('too_large');
          try {
            revision = await request('set:' + revision + ':' + text);
          } catch (cause) {
            if (!String(cause).includes('conflict')) throw cause;
            const error = new Error('conflict');
            error.code = 'conflict';
            error.unsavedValue = JSON.parse(text);
            throw error;
          }
        }
      });
    })();
""".trimIndent()
