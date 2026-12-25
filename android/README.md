# دستیار خبری — Android app (1.0)

The news site (https://shahabsh13.github.io/shahabai-news/) full screen in a WebView, plus:

- **FPL sign-in** (`FplSession.kt`): a full-screen FPL WebView; the step-1 hook (`assets/fpl_hook.js`) captures the
  bearer token (`X-API-Authorization`), the screen closes, and the token is kept encrypted with an Android Keystore
  AES-GCM key (`TokenStore.kt`). `/api/me/` + `/api/my-team/{entry}/` are fetched natively; when the token is expired
  or refused, FPL is loaded in a hidden WebView so its oidc client can renew, and the request is repeated from inside it.
- **Bridge for the site**: `window.NewsApp` (`assets/newsapp_bridge.js`), injected only on `https://shahabsh13.github.io`
  (document-start script + `addWebMessageListener("NewsAppBridge")`): `isApp()`, `state()`, `login()`, `logout()`,
  `getTeam()`, `setTheme()`, `setNotify()`, `setNotifyCats()`; native answers via `window.__newsAppPush` + `newsapp` event.
- **Notifications** (`Notify.kt`, `NotifyLogic.kt`): WorkManager every 15 min (network required) polls `data/notify.json`
  (written by `scripts/split_news.py`), same kinds as the site's web push: new news in the active categories (≤3 each,
  else a summary), FPL deadline ~2 h before, stale-news alert. Seen ids in SharedPreferences; no FCM.
- **Update check** (`UpdateLogic.kt`): once a day, GitHub latest release `app-v1.0.N` vs versionCode N → dialog «نسخه‌ی جدید اپ».

Build: CI only (`.github/workflows/android.yml`): JS tests → Kotlin unit tests → keystore from the
`shahab-app-signing` Cloudflare worker (GitHub OIDC, main + this workflow only) → `assembleRelease` → apksigner/aapt →
release `app-v1.0.<run>` with `news-assistant.apk` (stable link: `releases/latest/download/news-assistant.apk`).
