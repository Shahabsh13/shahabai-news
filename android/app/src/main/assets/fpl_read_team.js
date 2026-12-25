/*
 * Reads the signed-in user's pending team from the page context (same origin,
 * so cookies + CORS are fine). Native calls:
 *   window.__hkReadTeam(token, fallbackEntry)
 * and receives {type:'result', ...} or {type:'error', ...} via HarkBridge.
 */
(function () {
  'use strict';
  function post(obj) {
    try { window.HarkBridge && window.HarkBridge.postMessage(JSON.stringify(obj)); } catch (e) {}
  }
  async function getJson(path, token) {
    var headers = { 'Accept': 'application/json' };
    if (token) headers['X-API-Authorization'] = 'Bearer ' + token;
    var f = window.__hkOrigFetch || window.fetch;
    var r = await f.call(window, path, { headers: headers, credentials: 'include', cache: 'no-store' });
    var text = await r.text();
    var data = null;
    try { data = JSON.parse(text); } catch (e) { data = { raw: text.slice(0, 300) }; }
    return { status: r.status, data: data };
  }
  window.__hkReadTeam = async function (token, fallbackEntry) {
    try {
      token = token || window.__hkToken || null;
      var me = await getJson('/api/me/', token);
      var entry = me.data && me.data.player && me.data.player.entry;
      var entrySource = 'api/me';
      if (!entry) { entry = fallbackEntry; entrySource = 'fallback'; }
      if (!entry) { post({ type: 'error', step: 'me', status: me.status, detail: me.data }); return; }

      var team = await getJson('/api/my-team/' + entry + '/', token);
      if (team.status !== 200 || !team.data || !team.data.picks) {
        post({ type: 'error', step: 'my-team', status: team.status, detail: team.data, meStatus: me.status });
        return;
      }
      var info = await getJson('/api/entry/' + entry + '/', null);
      var boot = await getJson('/api/bootstrap-static/', null);

      var els = {}, teams = {}, types = {};
      if (boot.data && boot.data.elements) {
        (boot.data.teams || []).forEach(function (t) { teams[t.id] = t.short_name; });
        (boot.data.element_types || []).forEach(function (t) { types[t.id] = t.singular_name_short; });
        boot.data.elements.forEach(function (e) {
          els[e.id] = { name: e.web_name, team: teams[e.team] || '', pos: types[e.element_type] || '' };
        });
      }
      var nextEvent = null;
      (boot.data && boot.data.events || []).forEach(function (ev) { if (ev.is_next) nextEvent = { id: ev.id, deadline: ev.deadline_time }; });

      var picks = team.data.picks.map(function (p) {
        var e = els[p.element] || {};
        return {
          element: p.element, name: e.name || ('#' + p.element), team: e.team || '', pos: e.pos || '',
          position: p.position, is_captain: !!p.is_captain, is_vice_captain: !!p.is_vice_captain,
          multiplier: p.multiplier, selling_price: p.selling_price, purchase_price: p.purchase_price
        };
      });
      post({
        type: 'result',
        entry: entry,
        entrySource: entrySource,
        meStatus: me.status,
        player: me.data && me.data.player ? { first_name: me.data.player.first_name, last_name: me.data.player.last_name } : null,
        teamName: info.data && info.data.name || null,
        nextEvent: nextEvent,
        picks: picks,
        transfers: team.data.transfers || null,
        chips: (team.data.chips || []).map(function (c) { return { name: c.name, status: c.status_for_entry }; })
      });
    } catch (e) {
      post({ type: 'error', step: 'exception', detail: String(e && e.message || e) });
    }
  };

  /* app 1.0: raw /api/me/ + /api/my-team/{entry}/ for the news site (native passes it on). */
  window.__hkRawTeam = async function (token, rid) {
    try {
      token = token || window.__hkToken || null;
      if (!token) { post({ type: 'raw', rid: rid, ok: false, step: 'token', status: 0 }); return; }
      var me = await getJson('/api/me/', token);
      var entry = me.data && me.data.player && me.data.player.entry;
      if (me.status !== 200 || !entry) { post({ type: 'raw', rid: rid, ok: false, step: 'me', status: me.status }); return; }
      var team = await getJson('/api/my-team/' + entry + '/', token);
      if (team.status !== 200 || !team.data || !team.data.picks) { post({ type: 'raw', rid: rid, ok: false, step: 'my-team', status: team.status }); return; }
      var pl = me.data.player;
      post({ type: 'raw', rid: rid, ok: true, token: token,
        me: { entry: entry, first_name: pl.first_name || '', last_name: pl.last_name || '' },
        team: { picks: team.data.picks, chips: team.data.chips || [], transfers: team.data.transfers || null } });
    } catch (e) {
      post({ type: 'raw', rid: rid, ok: false, step: 'exception', status: 0, detail: String(e && e.message || e) });
    }
  };
})();
