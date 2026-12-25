/*
 * window.NewsApp — the Android app's API for the news site (injected only on https://shahabsh13.github.io).
 * Messages go to native through window.NewsAppBridge.postMessage(JSON); native answers by calling
 * window.__newsAppPush(obj), which also fires a "newsapp" event on window (detail = obj).
 *   NewsApp.isApp() → true;  NewsApp.version → "1.0.N"
 *   NewsApp.state() → {fpl:{loggedIn, expired, tokenExpired, entry}, notify:{on, perm}}
 *   NewsApp.login() / logout()        FPL sign-in screen / sign out (events {type:"login", ok}, {type:"state"})
 *   NewsApp.getTeam() → Promise<{ok:true, me:{entry,first_name,last_name}, team:{picks,chips,transfers}, at}
 *                               | {ok:false, error:"notlogged"|"expired"|"network"|"server"|"timeout"}>
 *   NewsApp.setTheme(dark, bg)        status bar colour
 *   NewsApp.setNotify(on, cats) / setNotifyCats(cats)   native notifications (event {type:"notify", on, perm})
 * __NA_STATE__ and __NA_VERSION__ are filled in by the app.
 */
(function () {
  'use strict';
  if (window.NewsApp && window.NewsApp.__v) return;
  var st = __NA_STATE__, ver = '__NA_VERSION__', seq = 0, wait = {};
  function send(o) { try { var b = window.NewsAppBridge; if (b && b.postMessage) b.postMessage(JSON.stringify(o)); } catch (e) {} }
  function emit(d) { try { window.dispatchEvent(new CustomEvent('newsapp', { detail: d })); } catch (e) {} }
  window.__newsAppPush = function (m) {
    if (!m || typeof m !== 'object') return;
    if (m.state) st = m.state;
    if (m.type === 'team' && m.rid && wait[m.rid]) { var f = wait[m.rid]; delete wait[m.rid]; f(m); }
    emit(m);
  };
  window.NewsApp = {
    __v: 1,
    version: ver,
    isApp: function () { return true; },
    state: function () { try { return JSON.parse(JSON.stringify(st || {})); } catch (e) { return {}; } },
    login: function () { send({ cmd: 'login' }); },
    logout: function () { send({ cmd: 'logout' }); },
    getTeam: function () {
      return new Promise(function (res) {
        var rid = 'r' + (++seq) + '_' + Date.now();
        wait[rid] = res;
        send({ cmd: 'getTeam', rid: rid });
        setTimeout(function () { if (wait[rid]) { delete wait[rid]; res({ type: 'team', rid: rid, ok: false, error: 'timeout' }); } }, 90000);
      });
    },
    setTheme: function (dark, bg) { send({ cmd: 'theme', dark: !!dark, bg: String(bg || '') }); },
    setNotify: function (on, cats) { send({ cmd: 'notify', on: !!on, cats: Array.isArray(cats) ? cats : [] }); },
    setNotifyCats: function (cats) { send({ cmd: 'notifyCats', cats: Array.isArray(cats) ? cats : [] }); }
  };
  send({ cmd: 'hello' });
})();
