package io.github.itsonu.opentransfer

import android.content.Context
import android.content.Intent
import android.media.MediaScannerConnection
import android.net.Uri
import android.util.Log
import org.json.JSONObject

/**
 * Passed to `open_transfer.android.start()`; Python calls [onEvent] (on its own threads)
 * with `"offer"`, `"offer_over"`, `"received"` and `"clipboard"` events, and opens the files on
 * the Shelf with [openFile]. Must stay a public class with public methods so Chaquopy can call
 * them by reflection.
 */
class PythonEvents(context: Context) {
    private val app: Context = context.applicationContext

    fun onEvent(name: String, json: String) {
        try {
            when (name) {
                "offer" -> if (!TransferService.isUiVisible) Notifications.showOffer(app, json)
                // Answered on any screen, taken back or expired.
                "offer_over" -> Notifications.clearOffer(app, JSONObject(json).optString("id"))
                // A clip from another of your devices: straight onto the clipboard.
                "clipboard" -> ClipSync.write(app, json)
                "received" -> {
                    val path = JSONObject(json).optString("path")
                    if (path.isNotEmpty()) {
                        // So received photos and videos show up in Gallery right away.
                        MediaScannerConnection.scanFile(app, arrayOf(path), null, null)
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(LOG_TAG, "Couldn't handle the '$name' event", e)
        }
    }

    /** A new descriptor for a file on the Shelf (Python closes it), or -1: gone, or no access any more. */
    fun openFile(uri: String): Int =
        try {
            app.contentResolver.openFileDescriptor(Uri.parse(uri), "r")?.detachFd() ?: -1
        } catch (e: Exception) {
            -1
        }

    /** It's off the Shelf. Android keeps an app's newest 512 permissions (128 on Android 10). */
    fun forgetFile(uri: String) {
        try {
            app.contentResolver.releasePersistableUriPermission(
                Uri.parse(uri),
                Intent.FLAG_GRANT_READ_URI_PERMISSION,
            )
        } catch (e: SecurityException) {
            Log.i(LOG_TAG, "No permission to give back")
        }
    }

    private companion object {
        const val LOG_TAG = "OpenTransfer"
    }
}
