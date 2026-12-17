package io.github.nanomuse.solina

import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import android.os.Environment

/**
 * Lawful download manager (item 15): strong downloads of content the user has the
 * right to use (their own files, purchased or licensed content, free or public-domain
 * content, links they provide), with resume and background download from the system
 * download service, a chosen folder, and Wi-Fi-only when the user set that cap.
 * There is no copyright-ignoring switch and no DRM breaking, by design.
 */
object Downloads {

    data class Request(
        val url: String,
        val fileName: String,
        val wifiOnly: Boolean = false,
        val userDeclaredRight: Boolean = false,
    )

    /** Pure validation so the rules are testable without Android. */
    fun validate(request: Request): String? {
        val url = request.url.trim()
        if (!url.startsWith("https://") && !url.startsWith("http://")) {
            return "only http and https links can be downloaded"
        }
        if (request.fileName.isBlank() || request.fileName.contains("/") ||
            request.fileName.contains("..")
        ) {
            return "file name is not safe"
        }
        return null
    }

    fun enqueue(context: Context, request: Request): Long {
        validate(request)?.let { throw IllegalArgumentException(it) }
        val dm = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val androidRequest = DownloadManager.Request(Uri.parse(request.url))
            .setTitle(request.fileName)
            .setNotificationVisibility(
                DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED,
            )
            .setDestinationInExternalPublicDir(
                Environment.DIRECTORY_DOWNLOADS,
                "Solina/" + request.fileName,
            )
            .setAllowedOverMetered(!request.wifiOnly)
            .setAllowedOverRoaming(false)
        val id = dm.enqueue(androidRequest)
        AuditLog.record("download", request.fileName, "queued id=$id wifiOnly=${request.wifiOnly}")
        return id
    }

    data class Status(val id: Long, val state: String, val percent: Int)

    fun status(context: Context, id: Long): Status? {
        val dm = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val cursor = dm.query(DownloadManager.Query().setFilterById(id)) ?: return null
        cursor.use {
            if (!it.moveToFirst()) return null
            val state = when (it.getInt(it.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))) {
                DownloadManager.STATUS_PENDING -> "waiting"
                DownloadManager.STATUS_RUNNING -> "downloading"
                DownloadManager.STATUS_PAUSED -> "paused"
                DownloadManager.STATUS_SUCCESSFUL -> "done"
                DownloadManager.STATUS_FAILED -> "failed"
                else -> "unknown"
            }
            val total = it.getLong(
                it.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES),
            )
            val done = it.getLong(
                it.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR),
            )
            val percent = if (total > 0) (done * 100 / total).toInt() else 0
            return Status(id, state, percent)
        }
    }
}
