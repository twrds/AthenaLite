package app.athenalite.mobile

// Updating the app on Android (docs/PLAN-mobile.md, stage 7, src/update.rs).
//
// The app has downloaded the new version from the computer into its own cache and checked it. Here
// Android's installer is asked to install it: Android shows its own screen, and installs only an
// app signed with the same key as this one. The first time, Android asks the person to let Project
// Athena install apps; the page then says to tap Update again.

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.core.content.FileProvider
import app.tauri.annotation.Command
import app.tauri.annotation.InvokeArg
import app.tauri.annotation.TauriPlugin
import app.tauri.plugin.Invoke
import app.tauri.plugin.JSObject
import app.tauri.plugin.Plugin
import java.io.File

@InvokeArg
class InstallArgs {
  var path: String = ""
}

@TauriPlugin
class InstallPlugin(private val activity: Activity) : Plugin(activity) {
  @Command
  fun install(invoke: Invoke) {
    val args = invoke.parseArgs(InstallArgs::class.java)
    val file = File(args.path).canonicalFile
    // Only the update the app itself downloaded, in its own cache.
    if (!file.path.startsWith(activity.cacheDir.canonicalPath + File.separator) || !file.isFile) {
      invoke.reject("The update is missing. Try again.")
      return
    }
    val answer = JSObject()
    if (!activity.packageManager.canRequestPackageInstalls()) {
      activity.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${activity.packageName}")))
      answer.put("allow", true)
      invoke.resolve(answer)
      return
    }
    val uri = FileProvider.getUriForFile(activity, "${activity.packageName}.fileprovider", file)
    val intent = Intent(Intent.ACTION_VIEW)
      .setDataAndType(uri, "application/vnd.android.package-archive")
      .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    activity.startActivity(intent)
    answer.put("started", true)
    invoke.resolve(answer)
  }
}
