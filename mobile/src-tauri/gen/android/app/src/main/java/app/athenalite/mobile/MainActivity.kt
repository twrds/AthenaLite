package app.athenalite.mobile

import android.content.Intent
import android.os.Bundle
import android.view.View
import androidx.activity.enableEdgeToEdge
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

class MainActivity : TauriActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge()
    super.onCreate(savedInstanceState)
    // The keyboard: edge to edge, Android no longer makes the page shorter when the keyboard opens,
    // so the chat box would sit under it. The page ends at the top of the keyboard instead, and
    // sees the keyboard (static/js/phone/shell.js, followKeyboard).
    val content = findViewById<View>(android.R.id.content)
    ViewCompat.setOnApplyWindowInsetsListener(content) { view, insets ->
      view.setPadding(0, 0, 0, insets.getInsets(WindowInsetsCompat.Type.ime()).bottom)
      insets
    }
    // Shared from another app while Project Athena was closed.
    if (savedInstanceState == null) ShareInbox.take(this, intent)
  }

  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    ShareInbox.take(this, intent)
  }
}
