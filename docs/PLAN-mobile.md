# Project Athena on a phone: a new phone layout, then a phone app

Status: design approved 4 Dec 2026 (all recommendations, plus the five tweaks below). Mockups:
`docs/mockups/mobile.html` (open it in a browser; every phone works). Stages 1 and 2 shipped in 0.8.0 and stage 3 in 0.8.1 (4 Dec). Part 2 (the phone app) is next.

The phone layout from 0.7.0 works, but it is the desktop squeezed: the model menu runs off the screen, the chat box
holds five controls in one row, and the bottom bar has five tabs. This plan redoes the phone layout around one chat
box and a drawer, in the desktop's own look, and then wraps it in an app for iPhone and Android that reaches the
computer over Tailscale or Headscale, as the browser does today.

## Choices

1. **The app: Tauri 2 mobile, with the phone layout inside the app.** The same Tauri as the desktop app. The app
   ships its own copy of `static/`, opens at once on its own screens, and talks to the computer over the API with a
   key it keeps in the Keychain (iOS) or Keystore (Android). Not chosen: an app that only shows the computer's page
   (a blank screen whenever Tailscale is off, and it still feels like a website); Swift and Kotlin apps (three
   frontends to keep in step).
2. **Navigation: a drawer and three tabs.** The drawer has Notes, Vault, Apps and the chats, with New chat, search
   and Settings at the bottom. The tab bar has Chat, Notes and Apps. A chat hides the tab bar so the answer gets the
   room.
3. **Notifications: only while the app is open, in the first version.** Push on iOS needs a relay server holding an
   Apple key, which is a service of ours that sees when something happens. Decided later, on its own.
4. **Home: your own recent work.** Up to three cards (a chat, an agent or workflow run that finished, an app) and no
   suggestions.
5. **Shipping: Android first, iOS when the Apple account is ready.** The Android app is an APK on the GitHub release.
   The iOS app needs a paid Apple developer account, for TestFlight as well as the App Store; until then the
   browser's Add to Home Screen stays the iPhone's way in.

## The look

The approved tweaks to the first mockups:

1. **Where an app fits** shows as two icons, a monitor and a phone. Green fits; a yellow phone means it may work on a
   phone but is not checked; no icon means the app is not made for that screen. An app made for a phone only shows
   only the phone, green.
2. **The connection dot** in the drawer and in Settings: green when connected, yellow while reconnecting or when the
   connection drops in and out, red when the computer cannot be reached.
3. **The drawer** covers the whole screen over the page, blurred. New chat, search and Settings are icons with no
   words, the same size and in the same spot as the tabs.
4. **The tabs** are three icons with no words, floating over the page; the highlight sits behind the current one.
5. **Motion**: the tab highlight slides to the tab picked, screens rise in, rows follow one after another, the drawer's
   blur and rows come in and go out, sheets slide down when they close, segmented controls slide their highlight, the
   send and mic buttons swap with a small pop, and a step at work shimmers. Nothing moves when the phone asks for
   reduced motion.

These two signals (fit and connection) are the only colors in the app's own frame: `--ok`, `--warn` and `--bad`, from
the content colors green, amber and red.

The desktop's design language, laid out for a thumb:

- the theme tokens from `athena.css`, light and dark; no new colors for the app itself apart from the status colors
  above (the mockup also adds `--bubble`, `--group` and `--veil`, three neutrals);
- the serif for screen titles and the greeting, the mark, the icon set and its stroke weight;
- hairlines and no shadows; sheets and the drawer sit above a dimmed page;
- 44 px touch targets, 16 px text in fields, the notch and the home bar kept clear;
- round 44 px buttons at the top, a pill-shaped chat box, bottom sheets with a grabber;
- the same words for things as the desktop.

## Part 1 (0.8.0 and 0.8.1): the new phone layout, in the browser

Built in the existing phone layout (`static/js/phone/`, `static/css/phone.css`), so it reaches every phone that opens
Project Athena today. The desktop layout does not change.

### Stage 1: the shell

- A bottom sheet component: grabber, drag down to close, the scrim closes it, Escape and the back gesture close it,
  focus stays inside while it is open.
- The drawer: from the menu button and a swipe from the left edge, over the page blurred. The connection line with
  its dot (from the live stream: open is green, reconnecting is yellow, still not back after 20 seconds is red).
  Chat, Notes, Vault, Apps; the chats newest first, grouped Today, Yesterday, This week, Older; a running chat shows a
  dot. New chat, Search (a sheet that searches every chat) and Settings as three icons where the tabs are.
- The top bar: menu, the model and the computer it runs on, new chat. Until stage 2 the model opens today's model
  menu, as a sheet from the bottom.
- The tabs: Chat, Notes and Apps as floating icons, the highlight sliding to the one picked. Shown on Home, Notes and
  Apps; a chat, the Vault and Settings have none.
- Settings on a phone starts small: this phone's name, Sign out, and Full version (until today in More). Stage 3
  fills it in.
- Chat (`#/chat`) is Home now; the chat list moves into the drawer and `phone/chats.js` goes.
- Home: the mark, a greeting by the time of day, "What can I help with?", the recent work cards, the chat box.
  `GET /api/recent` returns the three cards (latest chat, latest finished run, latest changed app).

### Stage 2: chat

- The chat box: **+**, the text, then the mic (the keyboard's own dictation) or send, and stop while it answers.
  Sits above the keyboard (`visualViewport`).
- The + sheet: Camera, Photos, Files; From the Vault; Search the web; Changes (Ask first or Auto); Reasoning (the
  levels the model has).
- The model sheet: search, grouped by where the model runs, what each model can do, the current one checked.
  What a model can do shows only what is known for sure: its size when the name says it (27B), and "thinks"
  when it takes a reasoning setting. Reading images is learned only when a model refuses one, so it is not shown.
  A group of more than 8 models shows as one row that opens it.
- Messages: yours in a bubble, answers full width. Thinking and each tool step fold into one line that opens.
  Copy, Ask again, and More (Save as note, Share) under an answer. Ask again is under the last answer only, and
  Share only where the phone's browser can share.
- The mic does not record: no browser dictation keeps the voice on the device, so it brings up the keyboard,
  whose own mic dictates.

### Stage 3: Notes, Apps, Vault, Settings

- Notes: serif title, pinned first, two-line snippets; the editor full screen.
- Apps: two cards a row with the fit icons. `apppage.phone_check` gains a third answer: "fits", "maybe" (only small
  problems, such as a hover that reveals something, or the page was never checked) and "no" (a fixed width or fixed
  grid columns wider than a phone). Each app also says whether it fits a computer: "no" only for a page written for a
  phone (a `max-width` under 600 px on the main element); `fitsPhone` becomes `fits: {computer, phone}`, and the old
  field stays for older pages.
- Vault: folders and files, + to add a photo, a picture from the camera or a file into the folder you are in.
  The folder you are in is the open file's folder, or else the folder last opened in the list.
- Settings on a phone: this device, Connection, Default model, Search the web, Appearance, Full version, About,
  Sign out this phone. Settings only the computer may change are not shown. The default model is shown with
  "Set on the computer": choosing it goes through /api/setup, which only the computer may write. Appearance is
  kept on the phone and leaves the computer's look alone.

## Part 2 (0.9.0): the phone app

### Stage 4: what the computer needs

- **A key for the app.** Sign-in today puts the device key in an HttpOnly cookie (`pa_device`). The app signs in
  with the same six-digit code and gets the key in the answer instead (`POST /api/devices/signin` with
  `"client": "app"`). It sends it as `Authorization: Bearer`. `core/middleware.py` accepts either. Signing out or
  removing the device on the computer ends both.
- **Requests from the app.** The app's pages come from `tauri://localhost` (iOS) and `http://tauri.localhost`
  (Android). The computer answers those two origins, only with a key, and nothing else across origins.
- **One scan to connect.** Add a device shows one QR code with the address and the code
  (`projectathena://connect?url=...&code=...`). The app scans it, connects and signs in. The address alone stays
  for a browser.
- **Versions.** `GET /api/version` says the computer's version and the oldest app it works with. The app says
  "Update Project Athena on the computer" or "Update this app" before anything breaks.

### Stage 5: the app

- `mobile/` with its own Tauri project: no backend inside, `static/` copied in at build time, one setting for the
  computer's address.
- Connect, Sign in, Can't reach the computer (Tailscale off, the computer asleep, Project Athena quit; tries again
  when the network changes).
- The key in the Keychain or Keystore. App lock with Face ID or a fingerprint (Tauri's biometric plugin), off by
  default. Haptics on send and on long-press.
- Notifications while the app is open, when a chat or a run finishes (Tauri's notification plugin).
- Camera and Photos through the file picker, which both systems already offer.

### Stage 6: share to Project Athena

- iOS: a Share Extension. Android: a share target in the manifest. A small plugin of our own hands the files and
  text to the app.
- The sheet: a message, then Start a new chat, Add to a chat, or Save in the Vault.

### Stage 7: builds and release

- The release workflow builds the Android APK, signed with a key kept as a repository secret, and adds it to the
  release with its checksum.
- iOS builds on the macOS runner once the Apple account exists, and goes to TestFlight by hand. The App Store needs a
  demo computer or a video for the reviewer.

## Risks and checks

- **Headscale has no HTTPS certificates**, so those users connect to `http://` and a 100.x address. iOS blocks plain
  HTTP unless the app declares an exception, and App Review may ask why. Checked first in stage 5 with a Headscale
  test; the fallback is to ask Headscale users for a certificate of their own.
- **Tauri mobile is younger than Tauri desktop.** Stage 5 starts with a bare app on a real iPhone and Android phone
  before anything else is built on it.
- **The app and the computer drift apart.** The version check above, and the API only grows: new fields are added,
  old ones kept.
- **The keyboard.** iOS and Android WebViews move the page differently when the keyboard opens. Tested on both.

## Tests

- jsdom (`tests/phone.test.mjs` and new suites): the drawer, the sheets, Home and its cards, the chat box states,
  the + and model sheets, the tab bar, and Settings on a phone.
- pytest: `/api/recent`, the app key and Bearer sign-in, the two app origins and nothing else, the version
  check, the QR link.
- `cargo test` for the share plugin's parsing. A checklist for the real devices: Connect by QR, by address, the
  lock, share from Photos, Tailscale off and on.
