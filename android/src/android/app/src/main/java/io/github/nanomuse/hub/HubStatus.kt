package io.github.nanomuse.hub

import com.openminis.app.R

/** Local connection state. A missing roster tells us nothing about the other devices. */
enum class HubStatus(val label: Int) {
    DISABLED(R.string.nm_devices_off),
    SIGNED_OUT(R.string.nm_cloud_row_sign_in),
    CONNECTING(R.string.nm_devices_connecting),
    RETRYING(R.string.nm_hub_err_disconnected),
    REFUSED(R.string.nm_devices_refused),
    PAUSED(R.string.nm_devices_paused),
    CONNECTED(R.string.nm_devices_connected);

    fun peerLabel(online: Boolean): Int = when {
        this != CONNECTED -> label
        online -> R.string.nm_devices_online
        else -> R.string.nm_devices_offline
    }

    companion object {
        fun socket(connected: Boolean, detail: String): HubStatus = when {
            connected -> CONNECTED
            detail == "bad_key" || detail == "bad_device" -> REFUSED
            detail == "hub_paused" -> PAUSED
            detail == "connecting" || detail == "replaced" -> CONNECTING
            else -> RETRYING
        }
    }
}
