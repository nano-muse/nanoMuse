package io.github.nanomuse.browser

import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.openminis.app.browser.BrowserUseJS
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class BrowserTypingTest {
    @Test fun replaceAndClearFieldsWithoutSimulatingKeystrokesOrSubmitting() {
        val text = "一行🙂\n".repeat(300)
        val script = """
            (function() {
                var field = document.getElementById('body');
                var edits = [], keys = 0;
                field.oninput = function(e) { edits.push([e.data, field.value]); };
                field.onkeydown = function() { keys++; };
                var filled = JSON.parse(${BrowserUseJS.type("#body", text)});
                var cleared = JSON.parse(${BrowserUseJS.type("#body", "")});
                var readonly = JSON.parse(${BrowserUseJS.type("#read", "ignored")});
                var blocked = JSON.parse(${BrowserUseJS.type("#disabled", "ignored")});
                var other = JSON.parse(${BrowserUseJS.type("#label", "ignored")});
                field.onbeforeinput = function(e) { e.preventDefault(); };
                var cancelled = JSON.parse(${BrowserUseJS.type("#body", "ignored")});
                return !!(filled.typed && cleared.typed && edits.length === 2 && keys === 0 &&
                    edits[0][0] === '${BrowserUseJS.jsQuote(text)}' && edits[0][1] === edits[0][0] &&
                    edits[1][1] === '' && field.value === '' &&
                    readonly.error && blocked.error && other.error && cancelled.error);
            })()
        """.trimIndent()
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val done = CountDownLatch(1)
        var result: String? = null
        lateinit var view: WebView
        instrumentation.runOnMainSync {
            view = WebView(instrumentation.targetContext)
            view.settings.blockNetworkLoads = true
            view.settings.javaScriptEnabled = true
            view.webViewClient = object : WebViewClient() {
                override fun onPageFinished(webView: WebView, url: String) {
                    webView.evaluateJavascript(script) { result = it; done.countDown() }
                }
            }
            view.loadDataWithBaseURL(null, """
                <textarea id="body"></textarea><input id="read" readonly>
                <fieldset disabled><input id="disabled"></fieldset><div id="label">Label</div>
            """.trimIndent(), "text/html", "utf-8", null)
        }
        try {
            assertTrue(done.await(10, TimeUnit.SECONDS))
            assertEquals("true", result)
        } finally {
            instrumentation.runOnMainSync { view.destroy() }
        }
    }
}
