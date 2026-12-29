package io.github.nanomuse.chat

import com.openminis.app.data.db.MessageEntity
import com.openminis.app.data.model.AgentContentPart
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.storage.MediaStore
import com.openminis.app.provider.openai.OpenAIProvider
import com.openminis.app.ui.chat.ChatViewModel
import java.io.File
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.mockito.Mockito

class ChatImageMimeTest {
    @get:Rule val temp = TemporaryFolder()

    @Test fun `a WebP in a saved JPEG attachment reaches the model as WebP on replay`() {
        val webp = File("src/main/res/drawable-nodpi/nm_avatar_idle.webp").readBytes()
        temp.newFile("photo.jpg").writeBytes(webp)
        val store = Mockito.mock(MediaStore::class.java)
        Mockito.`when`(store.mediaBaseDir).thenReturn(temp.root)
        val model = LLMModel("vision", "Vision", "test", inputModalities = listOf("text", "image"))
        val vm = Mockito.mock(ChatViewModel::class.java, Mockito.CALLS_REAL_METHODS)
        fun field(name: String, value: Any) {
            ChatViewModel::class.java.getDeclaredField(name).apply { isAccessible = true }.set(vm, value)
        }
        field("mediaStore", store)
        field("currentModel", model)
        val row = MessageEntity(
            "row", "session", "user",
            """[{"type":"mediaRef","value":{"relativePath":"photo.jpg","mimeType":"image/jpeg"}}]""",
            createdAt = 1, sortOrder = 0,
        )
        val restore = ChatViewModel::class.java.getDeclaredMethod(
            "toLLMMessage", MessageEntity::class.java, Boolean::class.javaPrimitiveType,
        ).apply { isAccessible = true }
        val message = restore.invoke(vm, row, true) as LLMMessage
        assertEquals("image/webp", message.imageParts.single().mimeType)
        assertArrayEquals(webp, (message.contentParts.single() as AgentContentPart.ImageData).data)
        val body = OpenAIProvider(apiKey = "test", model = model, basePath = "https://example.invalid/v1")
            .buildRequestBody(
                messages = listOf(message), systemPrompt = null, maxTokens = 64, stream = false,
                temperature = null, imageParts = emptyList(),
            )
        val url = body.getJSONArray("messages").getJSONObject(0).getJSONArray("content")
            .getJSONObject(0).getJSONObject("image_url").getString("url")
        assertTrue(url.startsWith("data:image/webp;base64,"))
    }

    @Test fun `resized images use their encoded type and incomplete signatures keep the original label`() {
        fun mime(header: String) = chatImageMime(header.toByteArray(Charsets.ISO_8859_1), "image/png")
        assertEquals("image/jpeg", mime("\u00ff\u00d8\u00ff\u00e0"))
        assertEquals("image/gif", mime("GIF87a"))
        assertEquals("image/gif", mime("GIF89a"))
        val png = "\u0089PNG\r\n\u001a\n".toByteArray(Charsets.ISO_8859_1)
        assertEquals("image/png", chatImageMime(png, "image/jpeg"))
        assertEquals("text/plain", chatImageMime(png, "text/plain"))
        for (data in listOf("", "GIF89", "\u00ff\u00d8", "RIFF1234WEB", "RIFF1234WAVE", "<svg/>")) {
            assertEquals("image/png", mime(data))
        }
        assertEquals("image/jpeg", chatImageMime(png.copyOf(4), "image/jpeg"))
    }
}
