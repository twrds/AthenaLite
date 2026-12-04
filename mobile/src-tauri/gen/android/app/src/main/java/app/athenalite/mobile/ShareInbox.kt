package app.athenalite.mobile

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

/**
 * What another app shares to Project Athena (docs/PLAN-mobile.md, stage 6).
 *
 * The files are copied into the app's own inbox (cache/share-inbox/<millis>-<random>/), with
 * share.json written last, and the app is told with projectathena://share. The computer's page
 * then asks the app for it (src-tauri/src/share.rs) and offers a new chat, a chat or the Vault.
 */
object ShareInbox {
  private const val MAX_FILES = 10

  fun take(activity: Activity, intent: Intent?) {
    if (intent == null) return
    val action = intent.action
    if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) return
    val text = listOfNotNull(intent.getStringExtra(Intent.EXTRA_TEXT)).joinToString("\n").trim()
    val uris = streams(intent).take(MAX_FILES)
    // Handled once: turning the screen does not share it again.
    intent.action = Intent.ACTION_MAIN
    if (text.isEmpty() && uris.isEmpty()) return
    val appContext = activity.applicationContext
    Thread {
      if (write(activity, uris, text, intent.type)) {
        activity.runOnUiThread {
          val nudge = Intent(Intent.ACTION_VIEW, Uri.parse("projectathena://share")).setPackage(appContext.packageName)
          nudge.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
          activity.startActivity(nudge)
        }
      }
    }.start()
  }

  @Suppress("DEPRECATION")
  private fun streams(intent: Intent): List<Uri> {
    if (intent.action == Intent.ACTION_SEND_MULTIPLE) {
      val list = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
      else intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
      return list?.filterNotNull() ?: emptyList()
    }
    val one = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
    else intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
    return listOfNotNull(one)
  }

  private fun nameOf(activity: Activity, uri: Uri): String? {
    activity.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
      if (cursor.moveToFirst()) {
        val name = cursor.getString(0)
        if (!name.isNullOrBlank()) return name
      }
    }
    return uri.lastPathSegment?.substringAfterLast('/')
  }

  private fun write(activity: Activity, uris: List<Uri>, text: String, fallbackType: String?): Boolean {
    val id = "${System.currentTimeMillis()}-${UUID.randomUUID().toString().take(8)}"
    val folder = File(File(activity.cacheDir, "share-inbox"), id)
    if (!folder.mkdirs()) return false
    val files = JSONArray()
    uris.forEachIndexed { n, uri ->
      try {
        val type = activity.contentResolver.getType(uri) ?: fallbackType?.takeIf { !it.contains('*') } ?: ""
        val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(type)
        var name = (nameOf(activity, uri) ?: "Shared ${n + 1}").replace(Regex("[\\\\/\\u0000-\\u001f]"), "_")
        if (!name.contains('.') && ext != null) name = "$name.$ext"
        val stored = if (ext != null) "$n.$ext" else "$n"
        activity.contentResolver.openInputStream(uri)?.use { input ->
          File(folder, stored).outputStream().use { output -> input.copyTo(output) }
        } ?: return@forEachIndexed
        files.put(JSONObject().put("name", name).put("type", type).put("file", stored))
      } catch (e: Exception) {
        // A file the other app would not hand over is left out.
      }
    }
    if (files.length() == 0 && text.isEmpty()) {
      folder.deleteRecursively()
      return false
    }
    File(folder, "share.json").writeText(JSONObject().put("text", text).put("files", files).toString())
    return true
  }
}
