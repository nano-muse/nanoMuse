package io.github.nanomuse.sandbox

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import com.openminis.app.offload.OffloadPermissionManager
import com.openminis.app.sandbox.NativeOffloadResult
import com.openminis.app.sandbox.offload.OffloadArgs
import com.openminis.app.sandbox.offload.OffloadOutput
import org.json.JSONObject

/** Read-only OS permission state. This neither authorizes a tool nor runs its permission flow. */
internal object PermissionDiagnostics {
    fun status(
        context: Context,
        args: OffloadArgs,
        granted: Boolean,
        permissions: List<String>,
    ) = result(0, describe(context, granted, permissions), args)

    fun denied(
        context: Context,
        args: OffloadArgs,
        permissions: List<String>,
    ): NativeOffloadResult {
        val body = describe(context, false, permissions)
        val states = body.getJSONObject("permissions")
        val missing = states.keys().asSequence()
            .filter { states.getString(it) != "granted" }.joinToString()
        val hint = if (missing.isEmpty()) "Permission check failed" else "Missing Android permission: $missing"
        body.put("error", "permission_denied")
            .put("message", "$hint. See ${body.getString("fix")}.")
        return result(77, body, args)
    }

    /** An Android denial does not tell us whether a dialog was shown, dismissed or blocked. */
    fun describe(context: Context, granted: Boolean, permissions: List<String>): JSONObject {
        val states = JSONObject()
        for (permission in permissions) {
            val state = when {
                ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED -> "granted"
                OffloadPermissionManager.hasAskedForPermission(context, permission) -> "not_granted"
                else -> "not_requested"
            }
            states.put(permission.substringAfterLast('.'), state)
        }
        val body = JSONObject().put("scope", "android").put("granted", granted).put("permissions", states)
        if (!granted) {
            // Before Android 13 notifications have a switch but no runtime permission.
            val setting = if (permissions.isEmpty() || Manifest.permission.POST_NOTIFICATIONS in permissions) {
                "Notifications"
            } else "Permissions"
            body.put("fix", "Android Settings → Apps → nanoMuse → $setting")
        }
        return body
    }

    private fun result(code: Int, body: JSONObject, args: OffloadArgs) =
        NativeOffloadResult(code, OffloadOutput.formatBody(body.toString(), args) + "\n")
}
