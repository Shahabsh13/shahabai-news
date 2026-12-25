# دستیار خبری — Android app

Step 1 (prototype): sign in to Fantasy Premier League inside a WebView and read the
pending team (`/api/my-team/{entry}/`) before the deadline.

- Kotlin, single Activity (`ir.shahab.newsassistant.MainActivity`), minSdk 24, targetSdk 35.
- `app/src/main/assets/fpl_hook.js` — captures the FPL token: reads
  `localStorage["oidc.user:https://account.premierleague.com/as:bfcbaf69-aade-4c1b-8f00-c1cb8a193030"].access_token`
  (fallback cookie `ACCESS_TOKEN`) and sniffs the `X-API-Authorization: Bearer …` header the
  FPL SPA adds to `/api/` calls (fetch + XHR). Injected at document start
  (`WebViewCompat.addDocumentStartJavaScript`, FPL origin only) and again after page load.
- `app/src/main/assets/fpl_read_team.js` — `/api/me/` → entry, `/api/my-team/{entry}/` with the header,
  `/api/entry/{id}/` + `/api/bootstrap-static/` for names.
- Bridge: `WebViewCompat.addWebMessageListener` named `HarkBridge`, allowed origin
  `https://fantasy.premierleague.com` only. Token kept in process memory only.
- Launcher icon: adaptive vector icon (`res/drawable/ic_launcher_*.xml`), with a monochrome layer.

Build: CI (`.github/workflows/android.yml`) runs the JS tests, `gradle assembleDebug`,
and publishes a prerelease `app-proto-<run>` with the APK. Locally: `cd android && gradle assembleDebug`
(Gradle 8.10+, JDK 17, Android SDK 35). JS tests: `python3 android/tests/test_fpl_hook.py`.
