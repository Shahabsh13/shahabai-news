/*
 * FPL auth-token capture hook (prototype).
 *
 * How the FPL web app authenticates (read from its bundle, 2026-12-26):
 *   - oidc-client-ts UserManager, authority https://account.premierleague.com/as,
 *     client_id bfcbaf69-aade-4c1b-8f00-c1cb8a193030, userStore = localStorage.
 *     => localStorage["oidc.user:https://account.premierleague.com/as:<client_id>"]
 *        holds JSON { access_token, refresh_token, expires_at, profile, ... }
 *   - Fallback: cookie ACCESS_TOKEN.
 *   - Every same-origin /api/ request gets header  X-API-Authorization: Bearer <access_token>
 *     (its "copilot" API gets plain Authorization: Bearer ...).
 *
 * This file is injected at document start (androidx.webkit) and again after
 * page load (evaluateJavascript). It is idempotent. It sends messages to native
 * through window.HarkBridge.postMessage(JSON string).
 */
(function () {
  'use strict';
  if (window.__hkHooked) { try { window.__hkScan && window.__hkScan(); } catch (e) {} return; }
  window.__hkHooked = true;

  var lastSent = null;
  function post(obj) {
    try {
      var b = window.HarkBridge;
      if (b && b.postMessage) b.postMessage(JSON.stringify(obj));
    } catch (e) {}
  }
  function sendToken(raw, source, exp) {
    if (!raw) return;
    var tok = String(raw).replace(/^\s*Bearer\s+/i, '').trim();
    if (tok.length < 20 || tok === 'undefined' || tok === 'null') return;
    window.__hkToken = tok;
    if (tok === lastSent) return;
    lastSent = tok;
    post({ type: 'token', token: tok, source: source, exp: exp || 0 });
  }

  // (a) storage / cookie
  function scanStorage() {
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (k && k.indexOf('oidc.user:') === 0) {
          var u = JSON.parse(localStorage.getItem(k) || 'null');
          if (u && u.access_token) {
            var exp = u.expires_at ? u.expires_at * 1000 : 0;
            if (!exp || exp > Date.now()) { sendToken(u.access_token, 'localStorage', u.expires_at || 0); return true; }
          }
        }
      }
    } catch (e) {}
    try {
      for (var j = 0; j < sessionStorage.length; j++) {
        var sk = sessionStorage.key(j);
        if (sk && sk.indexOf('oidc.user:') === 0) {
          var su = JSON.parse(sessionStorage.getItem(sk) || 'null');
          if (su && su.access_token && (!su.expires_at || su.expires_at * 1000 > Date.now())) { sendToken(su.access_token, 'sessionStorage', su.expires_at || 0); return true; }
        }
      }
    } catch (e) {}
    try {
      var m = document.cookie.match(/(?:^|;\s*)ACCESS_TOKEN=([^;]+)/);
      if (m) { sendToken(decodeURIComponent(m[1]), 'cookie'); return true; }
    } catch (e) {}
    return false;
  }
  window.__hkScan = scanStorage;

  // (b) header sniffing
  function isAuthName(n) {
    n = String(n).toLowerCase();
    return n === 'x-api-authorization' || n === 'authorization';
  }
  function scanHeaders(h, src) {
    if (!h) return;
    try {
      if (typeof Headers !== 'undefined' && h instanceof Headers) {
        h.forEach(function (v, k) { if (isAuthName(k) && /^Bearer\s/i.test(v)) sendToken(v, src + ':' + k); });
      } else if (Array.isArray(h)) {
        h.forEach(function (p) { if (p && isAuthName(p[0]) && /^Bearer\s/i.test(p[1])) sendToken(p[1], src + ':' + p[0]); });
      } else if (typeof h === 'object') {
        Object.keys(h).forEach(function (k) { if (isAuthName(k) && /^Bearer\s/i.test(h[k])) sendToken(h[k], src + ':' + k); });
      }
    } catch (e) {}
  }

  try {
    var origFetch = window.fetch;
    if (origFetch) {
      window.__hkOrigFetch = origFetch;
      window.fetch = function (input, init) {
        try {
          if (typeof Request !== 'undefined' && input instanceof Request) scanHeaders(input.headers, 'fetch');
          if (init) scanHeaders(init.headers, 'fetch');
        } catch (e) {}
        var p = origFetch.apply(this, arguments);
        // When we sit OUTSIDE the SPA's own fetch wrapper (late injection), the SPA
        // adds the header by mutating `init` / the Request; look again afterwards.
        try {
          var again = function () {
            try {
              if (typeof Request !== 'undefined' && input instanceof Request) scanHeaders(input.headers, 'fetch-after');
              if (init) scanHeaders(init.headers, 'fetch-after');
            } catch (e) {}
          };
          Promise.resolve().then(again);
          if (p && p.then) p.then(again, again);
        } catch (e) {}
        return p;
      };
    }
  } catch (e) {}

  try {
    var XHR = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (XHR && XHR.setRequestHeader) {
      var origSet = XHR.setRequestHeader;
      XHR.setRequestHeader = function (name, value) {
        try { if (isAuthName(name) && /^Bearer\s/i.test(value)) sendToken(value, 'xhr:' + name); } catch (e) {}
        return origSet.apply(this, arguments);
      };
    }
  } catch (e) {}

  // storage writes (oidc-client stores the user right after the login callback)
  try {
    var origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      var r = origSetItem.apply(this, arguments);
      try { if (String(k).indexOf('oidc.user:') === 0) setTimeout(scanStorage, 0); } catch (e) {}
      return r;
    };
  } catch (e) {}

  scanStorage();
  try { document.addEventListener('DOMContentLoaded', scanStorage); } catch (e) {}
  try { window.addEventListener('load', scanStorage); } catch (e) {}
  post({ type: 'hooked', href: String(location.href) });
})();
