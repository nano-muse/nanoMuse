package io.github.nanomuse.sync

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.openminis.app.R
import io.github.nanomuse.deeplink.OwnScheme
import kotlinx.coroutines.flow.MutableStateFlow

/** Notification taps navigate only. The proposal is looked up again in the current account,
 * with its owner, epoch and revision, before either button is offered. */
internal object ProposalNotice {
    private const val CHANNEL = "nanomuse_goal_proposals"
    val requested = MutableStateFlow<String?>(null)

    fun cancel(context: Context, route: String) {
        NotificationManagerCompat.from(context).cancel(route, 1)
    }

    fun show(context: Context, goal: SharedGoal): Boolean = runCatching {
        val manager = NotificationManagerCompat.from(context)
        if (!manager.areNotificationsEnabled() || !goal.pending) return false
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL, context.getString(R.string.nm_goals_title), NotificationManager.IMPORTANCE_DEFAULT),
        )
        val link = OwnScheme.intent(context, Uri.parse("minis://goals/${goal.route}"),
            Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val open = PendingIntent.getActivity(context, 0, link, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_nanomuse)
            .setContentTitle(context.getString(R.string.nm_goal_proposal))
            .setContentText(context.getString(R.string.nm_sync_from, goal.deviceName))
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setContentIntent(open).setAutoCancel(true).setOnlyAlertOnce(true).build()
        manager.notify(goal.route, 1, notification)
        true
    }.getOrDefault(false)
}
