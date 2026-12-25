/* FPL analysis for any team id, computed on the device.
   A port of scripts/collect_fpl.py (squad, captain_pick, sell, analysis) and scripts/fpl_ai.py
   (my_team, optimizer, chips, league) that reuses the model predictions exported in data/fpl_ai.json
   players[].pred. The optimizer is the same MILP as the server (pulp/CBC), solved with GLPK.
   FPLF.build(id, {get, solve, ai}) -> Promise<{fpl, ai}>; FPLF.league(...) -> Promise<league>.
   get(path) fetches an FPL API path ("/entry/1/"), solve(lp) solves a glpk.js model. */
(function (root) {
  "use strict";
  var POS = { 1: "GK", 2: "DEF", 3: "MID", 4: "FWD" };
  var POS_FA = { 1: "دروازه‌بان", 2: "مدافع", 3: "هافبک", 4: "مهاجم" };
  var PT = { GK: 1, DEF: 2, MID: 3, FWD: 4 };
  var SQUAD_N = { GK: 2, DEF: 5, MID: 5, FWD: 3 }, PK = ["GK", "DEF", "MID", "FWD"];
  var XI_RANGE = { GK: [1, 1], DEF: [3, 5], MID: [2, 5], FWD: [1, 3] };
  var OPT_WEIGHTS = [1.0, 0.85, 0.7], BENCH_W = 0.1, HIT = 4;
  var CHIP_FA = { wildcard: "وایلدکارت", freehit: "فری‌هیت", bboost: "بنچ بوست", "3xc": "کاپیتان سه‌برابر" };

  function f(x) { var v = parseFloat(x); return isFinite(v) ? v : 0; }
  function rnd(x, d) { return Number((+x).toFixed(d || 0)); }   /* rounds the exact binary value, like Python round() */
  function sum(a, k) { var s = 0; for (var i = 0; i < a.length; i++) s += k ? k(a[i], i) : a[i]; return s; }
  function by(k, desc) { return function (a, b) { var x = k(a), y = k(b); return desc ? y - x : x - y; }; }
  function maxBy(a, k) { var b = null, bv = -Infinity; a.forEach(function (x) { var v = k(x); if (v > bv) { bv = v; b = x; } }); return b; }
  function minBy(a, k) { var b = null, bv = Infinity; a.forEach(function (x) { var v = k(x); if (v < bv) { bv = v; b = x; } }); return b; }
  function safe(fn, d) { try { return fn(); } catch (e) { return d; } }
  function pool(items, n, fn) {
    var out = new Array(items.length), i = 0;
    var next = function () { if (i >= items.length) return Promise.resolve(); var k = i++; return Promise.resolve().then(function () { return fn(items[k]); }).then(function (v) { out[k] = v; }, function () { out[k] = null; }).then(next); };
    var ws = []; for (var w = 0; w < Math.min(n, items.length); w++) ws.push(next());
    return Promise.all(ws).then(function () { return out; });
  }
  function pf(x) { x = +x; return Number.isInteger(x) ? x + ".0" : String(x); }   /* Python str(float) */
  function fmtN(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }

  /* ---------------------------------------------------------- collect_fpl.py: squad + suggestions */
  function shirtUrl(teams, e) {
    var code = teams[e.team].code, gk = e.element_type === 1 ? "_1" : "";
    return "https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_" + code + gk + "-66.webp";
  }
  function upcomingMap(teams, fixtures) {
    var up = {}; Object.keys(teams).forEach(function (t) { up[t] = []; });
    fixtures.filter(function (x) { return x.event; }).sort(function (a, b) { return (a.event || 99) - (b.event || 99) || String(a.kickoff_time || "").localeCompare(String(b.kickoff_time || "")); })
      .forEach(function (fx) {
        [["team_h", "team_a", true, "team_h_difficulty"], ["team_a", "team_h", false, "team_a_difficulty"]].forEach(function (s) {
          var l = up[fx[s[0]]]; if (l && l.length < 5) l.push({ gw: fx.event, opp: teams[fx[s[1]]].short_name, home: s[2], fdr: fx[s[3]] });
        });
      });
    return up;
  }
  function recentOf(teams, sm) {
    return ((sm && sm.history) || []).slice(-5).map(function (x) {
      return { gw: x.round, opp: (teams[x.opponent_team] || {}).short_name, home: x.was_home, points: x.total_points, minutes: x.minutes,
        goals: x.goals_scored, assists: x.assists, cs: x.clean_sheets, bonus: x.bonus };
    });
  }

  function freeTransfers(history, started, upto, maxFt) {
    var chips = {}, rows = {}, ft = null;
    (history.chips || []).forEach(function (c) { chips[c.event] = c.name; });
    (history.current || []).forEach(function (r) { rows[r.event] = r; });
    for (var gw = started; gw < upto; gw++) {
      if (ft === null) { ft = 1; continue; }
      var used = (rows[gw] || {}).event_transfers || 0;
      if (chips[gw] !== "wildcard" && chips[gw] !== "freehit") ft = Math.max(ft - used, 0);
      ft = Math.min(maxFt, ft + 1);
    }
    return ft === null ? 1 : ft;
  }

  function bestXIpts(players) {
    var g = {}; PK.forEach(function (k) { g[k] = players.filter(function (p) { return p.pos === k; }).sort(by(function (p) { return p.points; }, true)); });
    var best = null;
    for (var d = 3; d < 6; d++) for (var m = 2; m < 6; m++) {
      var fw = 10 - d - m;
      if (fw < 1 || fw > 3 || g.GK.length < 1 || g.DEF.length < d || g.MID.length < m || g.FWD.length < fw) continue;
      var xi = g.GK.slice(0, 1).concat(g.DEF.slice(0, d), g.MID.slice(0, m), g.FWD.slice(0, fw)), tot = sum(xi, function (p) { return p.points; });
      if (!best || tot > best[0]) best = [tot, xi, d + "-" + m + "-" + fw];
    }
    return best;
  }

  function buildFpl(ctx) {
    var bs = ctx.bs, teams = ctx.teams, els = ctx.els, entry = ctx.entry, id = ctx.id;
    var events = bs.events, nxt = events.filter(function (e) { return e.is_next; })[0] || null;
    var curId = ctx.gw, picksData = ctx.picks, picks = (picksData.picks || []).map(function (p) { var c = {}; for (var k in p) c[k] = p[k]; return c; });
    var hist = picksData.entry_history || {}, bank = hist.bank != null ? hist.bank : (entry.last_deadline_bank || 0);
    var pending = [];
    if (nxt) ctx.transfers.forEach(function (t) {
      if (t.event === nxt.id) { pending.push(t); bank += (t.element_out_cost || 0) - (t.element_in_cost || 0); }
    });
    /* the incoming player takes the sold player's slot (starter/bench, C/V); chains (A→B then B→C) resolve in any list order */
    var left = pending.slice(), moved = true;
    while (left.length && moved) {
      moved = false;
      left = left.filter(function (t) {
        var p = picks.filter(function (x) { return x.element === t.element_out; })[0];
        if (!p || picks.some(function (x) { return x.element === t.element_in; })) return true;
        p.element = t.element_in; moved = true; return false;
      });
    }
    var upcoming = upcomingMap(teams, ctx.fixtures), rich = ctx.rich || {};
    function player(eid, pick) {
      var e = els[eid], news = e.news || "", fx = upcoming[e.team] || [], r = rich[eid] || {};
      var f3 = fx.slice(0, 3);
      return {
        id: eid, name: e.web_name, team: teams[e.team].short_name, shirt: shirtUrl(teams, e),
        pos: POS[e.element_type], pos_fa: POS_FA[e.element_type], price: e.now_cost / 10, form: f(e.form), ep_next: f(e.ep_next),
        total_points: e.total_points, gw_points: e.event_points || 0, selected_by: f(e.selected_by_percent),
        status: e.status, chance: e.chance_of_playing_next_round, news: news, news_fa: news && r.news === news ? (r.news_fa || "") : "",
        fixtures: fx, recent: ctx.recent[eid] || r.recent || [], fdr3: f3.length ? rnd(sum(f3, function (x) { return x.fdr; }) / f3.length, 1) : null,
        starter: ((pick || {}).position || 99) <= 11, captain: !!(pick || {}).is_captain, vice: !!(pick || {}).is_vice_captain, slot: (pick || {}).position
      };
    }
    var squad = picks.slice().sort(by(function (p) { return p.position; })).filter(function (p) { return els[p.element]; }).map(function (p) { return player(p.element, p); });
    var owned = {}, teamCount = {};
    squad.forEach(function (p) { owned[p.id] = 1; teamCount[p.team] = (teamCount[p.team] || 0) + 1; });
    var available = function (p) { return p.status === "a" || (p.chance != null && p.chance >= 75); };
    var cands = squad.filter(function (p) { return p.starter && available(p); }).sort(by(function (p) { return p.ep_next; }, true)), captain = null;
    if (cands.length) {
      var c = cands[0], fx0 = c.fixtures[0], why = "بیشترین امتیاز پیش‌بینی‌شده (" + pf(c.ep_next) + ") و فرم " + pf(c.form);
      if (fx0) why += "؛ بازی بعد با " + fx0.opp + " " + (fx0.home ? "در خانه" : "بیرون");
      captain = { name: c.name, team: c.team, reason: why, alt: cands[1] ? cands[1].name : null };
    }
    var sell = [];
    squad.forEach(function (p) {
      var reason = "";
      if (["i", "s", "u", "n"].indexOf(p.status) >= 0) reason = (p.status === "i" || p.status === "s") ? "مصدوم یا محروم" : "در دسترس نیست";
      else if (p.chance != null && p.chance < 75) reason = "احتمال بازی " + p.chance + "٪";
      else if (p.starter && p.ep_next < 2.5 && (p.fdr3 || 0) >= 3.5) reason = "پیش‌بینی امتیاز پایین و بازی‌های سخت";
      if (reason) sell.push({ id: p.id, name: p.name, team: p.team, pos: p.pos, price: p.price, reason: reason, news_fa: p.news_fa });
    });
    sell.forEach(function (s) {
      var budget = s.price + bank / 10, pt = PT[s.pos], pl = [];
      Object.keys(els).forEach(function (k) {
        var e = els[k];
        if (e.element_type !== pt || owned[e.id] || e.status !== "a" || e.now_cost / 10 > budget + 1e-9) return;
        var sh = teams[e.team].short_name;
        if ((teamCount[sh] || 0) - (sh === s.team ? 1 : 0) >= 3) return;
        pl.push(e);
      });
      pl.sort(by(function (e) { return f(e.ep_next) + f(e.form) * 0.3; }, true));
      s.replacements = pl.slice(0, 3).map(function (e) { var p = player(e.id); return { name: p.name, team: p.team, price: p.price, form: p.form, ep_next: p.ep_next, fixtures: p.fixtures, selected_by: p.selected_by }; });
    });
    var out = {
      id: String(id), generated_at: new Date().toISOString(), fetched_at: new Date().toISOString(), entry_id: +id, team_name: entry.name || "Team " + id,
      manager: [entry.player_first_name, entry.player_last_name].filter(Boolean).join(" "),
      overall_rank: entry.summary_overall_rank, total_points: entry.summary_overall_points,
      gw: curId, gw_points: entry.summary_event_points != null ? entry.summary_event_points : hist.points, gw_rank: entry.summary_event_rank,
      bank: bank / 10, team_value: (hist.value || 0) / 10, next_gw: nxt ? nxt.id : null, deadline: nxt ? nxt.deadline_time : null,
      pending_transfers: pending.length, captain_pick: captain, sell: sell, squad: squad, player_news: [],
      active_chip: picksData.active_chip || null,
      leagues: (((entry.leagues || {}).classic) || []).filter(function (l) { return l && l.league_type === "x" && l.id != null; })
        .map(function (l) { return { id: +l.id, name: l.name || "League " + l.id, rank: l.entry_rank != null ? +l.entry_rank : null, last_rank: l.entry_last_rank != null ? +l.entry_last_rank : null }; }),
      history: (ctx.history.current || []).map(function (c) { return { gw: +c.event, overall_rank: +c.overall_rank, points: +c.points, total_points: +c.total_points }; }),
      link: "https://fantasy.premierleague.com/entry/" + id + "/event/" + curId
    };
    try { out.analysis = buildAnalysis(ctx, curId, nxt, picksData, squad, bank, upcoming, pending); }
    catch (ex) { out.analysis = { error: "analysis failed: " + ex }; }
    out.ft = ((out.analysis.suggestions || {}).free_transfers || {}).left;
    if (out.ft == null) out.ft = 1;
    return out;
  }

  function sellPrice(ctx, pid, nowCost) {
    var buy = null, trs = ctx.transfers;
    for (var i = 0; i < trs.length; i++) if (trs[i].element_in === pid) { buy = trs[i].element_in_cost; break; }   // newest first
    if (buy == null) {
      var h = (ctx.summary[pid] && ctx.summary[pid].history) || [], st = ctx.entry.started_event || 1;
      var r = h.filter(function (x) { return x.round >= st; })[0];
      buy = r ? r.value : null;
    }
    if (buy == null) return [nowCost, false];
    return [nowCost > buy ? buy + Math.floor((nowCost - buy) / 2) : nowCost, true];
  }

  function buildAnalysis(ctx, curId, nxt, picksData, squad, bank, upcoming, pending) {
    var bs = ctx.bs, els = ctx.els, teams = ctx.teams, entry = ctx.entry, events = bs.events;
    var ev = events.filter(function (e) { return e.id === curId; })[0] || {}, eh = picksData.entry_history || {}, history = ctx.history || {};
    var live = {}; ((ctx.live || {}).elements || []).forEach(function (x) { live[x.id] = x.stats; });
    var chip = picksData.active_chip || null, capMult = chip === "3xc" ? 3 : 2;
    var pts = function (i) { return live[i] ? live[i].total_points : (els[i] ? els[i].event_points || 0 : 0); };
    var mins = function (i) { return live[i] ? live[i].minutes || 0 : 0; };
    var nm = function (i) { return els[i] ? els[i].web_name : String(i); };
    var tname = function (i) { return els[i] ? teams[els[i].team].short_name : ""; };
    var A = { gw: curId, finished: ev.finished, chip: chip, generated_at: new Date().toISOString() };
    safe(function () {
      var rows = history.current || [], cur = rows.filter(function (r) { return r.event === curId; })[0] || eh, prev = rows.filter(function (r) { return r.event === curId - 1; })[0];
      A.points = cur.points; A.hit = cur.event_transfers_cost || 0; A.average = ev.average_entry_score; A.highest = ev.highest_score;
      A.gw_rank = cur.rank; A.rank = cur.overall_rank;
      A.rank_change = prev && cur.overall_rank ? prev.overall_rank - cur.overall_rank : null;
      A.percentile = cur.percentile_rank;
      A.history = rows.map(function (r) { return { gw: r.event, rank: r.overall_rank, points: r.points }; });
      var diff = (A.points || 0) - (A.average || 0), v = diff > 0 ? "بالاتر از میانگین با " + diff + " امتیاز" : diff < 0 ? "پایین‌تر از میانگین با " + (-diff) + " امتیاز" : "دقیقاً هم‌اندازه میانگین";
      var rc = A.rank_change;
      if (rc) v += "؛ رتبه کلی " + fmtN(Math.abs(rc)) + " پله " + (rc > 0 ? "بالا رفت" : "پایین آمد");
      if (cur.percentile_rank) v += " (جزو " + cur.percentile_rank + "٪ برتر این هفته)";
      A.verdict = v;
    });
    var mine = (picksData.picks || []).filter(function (p) { return els[p.element]; }).map(function (p) {
      return { id: p.element, name: nm(p.element), team: tname(p.element), pos: POS[els[p.element].element_type], points: pts(p.element), minutes: mins(p.element),
        mult: p.multiplier || 0, slot: p.position, captain: p.is_captain, vice: p.is_vice_captain };
    });
    var xi = mine.filter(function (p) { return p.mult > 0; }), bench = mine.filter(function (p) { return p.mult === 0; });
    safe(function () {
      var c = mine.filter(function (p) { return p.captain; })[0], counted = c ? c.points * c.mult : 0;
      var b = xi.length ? maxBy(xi, function (p) { return p.points; }) : null, bp = b ? b.points * capMult : 0;
      var bonus = sum(mine.filter(function (p) { return p.mult > 1; }), function (p) { return p.points * (p.mult - 1); });
      A.captain = { name: c ? c.name : null, raw_points: c ? c.points : null, points: counted, played: !!(c && c.minutes > 0),
        best_possible_captain: b ? { name: b.name, points: bp } : null, lost_vs_best: Math.max((b ? b.points : 0) * (capMult - 1) - bonus, 0) };
    });
    safe(function () {
      var bb = bench.length ? maxBy(bench, function (p) { return p.points; }) : null;
      A.bench = { points_on_bench: eh.points_on_bench, best_bench_player: bb ? { name: bb.name, points: bb.points } : null,
        players: bench.slice().sort(by(function (p) { return p.slot; })).map(function (p) { return { name: p.name, points: p.points, minutes: p.minutes }; }),
        autosubs: (picksData.automatic_subs || []).map(function (s) { return { "in": nm(s.element_in), out: nm(s.element_out), in_points: pts(s.element_in) }; }) };
    });
    safe(function () {
      var r = bestXIpts(mine); if (!r) return;
      var capp = maxBy(r[1], function (p) { return p.points; }), optimal = r[0] + capp.points * (capMult - 1), actual = sum(mine, function (p) { return p.points * p.mult; });
      A.optimal = { points: optimal, formation: r[2], captain: capp.name, players: r[1].map(function (p) { return p.name; }), actual: actual, diff: optimal - actual,
        note: A.hit ? "امتیاز بدون کسر هزینه انتقال" : "" };
    });
    var allTr = ctx.transfers;
    safe(function () {
      var lst = allTr.filter(function (t) { return t.event === curId; }).map(function (t) {
        var ip = pts(t.element_in), op = pts(t.element_out);
        return { "in": nm(t.element_in), out: nm(t.element_out), in_points: ip, out_points: op, net: ip - op, in_cost: (t.element_in_cost || 0) / 10, out_cost: (t.element_out_cost || 0) / 10 };
      });
      var cost = eh.event_transfers_cost || 0, net = sum(lst, function (x) { return x.net; }) - cost;
      var v = !lst.length ? "این هفته انتقالی انجام نشد" : net > 0 ? "انتقال‌ها جواب داد: " + net + "+ امتیاز" : net < 0 ? "انتقال‌ها ضرر داد: " + net + " امتیاز" : "انتقال‌ها سود و ضرری نداشت";
      if (chip === "wildcard" || chip === "freehit") v += " (چیپ " + chip + " فعال بود)";
      A.transfers = { count: eh.event_transfers != null ? eh.event_transfers : lst.length, cost: cost, list: lst, net_total: net, verdict: v };
    });
    safe(function () {
      A.positions = {}; PK.forEach(function (k) { A.positions[k] = sum(xi.filter(function (p) { return p.pos === k; }), function (p) { return p.points; }); });
      var f3 = function (p) { return { name: p.name, team: p.team, pos: p.pos, points: p.points, minutes: p.minutes }; };
      A.top_performers = xi.slice().sort(by(function (p) { return p.points; }, true)).slice(0, 3).map(f3);
      A.flops = xi.slice().sort(function (a, b) { return a.points - b.points || a.minutes - b.minutes; }).slice(0, 3).map(f3);
    });

    var S = {}; A.suggestions = S;
    var ngw = nxt ? nxt.id : null; S.gw = ngw;
    var fxNext = function (p) { return p.fixtures.filter(function (x) { return x.gw === ngw; }); };
    var fdrNext = function (p) { var fx = fxNext(p); return fx.length ? sum(fx, function (x) { return x.fdr; }) / fx.length : null; };
    var ok = function (p) { return p.status === "a" || (p.chance || 0) >= 75; };
    safe(function () {
      var res = [];
      squad.forEach(function (p) {
        var fn = fdrNext(p); if (fn == null) return;
        var score = p.ep_next * 1.0 + p.form * 0.3 - (fn - 3) * 0.8; if (!ok(p)) score -= 3;
        var fx = fxNext(p), why = "پیش‌بینی " + pf(p.ep_next) + "، فرم " + pf(p.form) + "، بازی با " + fx.map(function (x) { return x.opp + " (" + (x.home ? "خانه" : "بیرون") + ")"; }).join("، ");
        if (fx.length > 1) why += "؛ دو بازی در این هفته";
        if (!p.starter) why += "؛ الان روی نیمکت است";
        if (!ok(p)) why += "؛ احتمال غیبت";
        res.push({ name: p.name, team: p.team, score: rnd(score, 2), reason: why });
      });
      S.captain = res.sort(by(function (x) { return x.score; }, true)).slice(0, 3);
    });
    var ft = safe(function () { return freeTransfers(history, entry.started_event || 1, ngw, 1 + ((bs.game_settings || {}).max_extra_free_transfers != null ? bs.game_settings.max_extra_free_transfers : 4)); }, null);
    var ftLeft = ft != null ? Math.max(ft - pending.length, 0) : null;
    S.free_transfers = { available: ft, already_made: pending.length, left: ftLeft,
      note: "محاسبه از روی تاریخچه (۱ انتقال در هفته، حداکثر ۵ ذخیره)؛ انتقال رایگان هدیه (مثل AFCON) حساب نشده" };
    safe(function () {
      var cnt = {}, owned = {}; squad.forEach(function (p) { cnt[p.team] = (cnt[p.team] || 0) + 1; owned[p.id] = 1; });
      var played = Math.max(curId || 1, 1);
      var rel = function (e) { return Math.min((e.minutes || 0) / (90 * played), 1.0); };
      var fdr3 = function (tid) { var fx = (upcoming[tid] || []).slice(0, 3); return fx.length ? sum(fx, function (x) { return x.fdr; }) / fx.length : 3; };
      var scoreE = function (e) { return f(e.ep_next) + f(e.form) * 0.5 + (3 - fdr3(e.team)) * 0.7 + rel(e); };
      var lowest = {}; squad.forEach(function (p) { if (!lowest[p.pos] || p.ep_next < lowest[p.pos].ep_next) lowest[p.pos] = p; });
      var weak = [];
      squad.forEach(function (p) {
        var why = [];
        if (p.status !== "a") why.push({ i: "مصدوم", s: "محروم", d: "مشکوک", u: "در دسترس نیست", n: "غایب" }[p.status] || "مشکل بازی");
        else if (p.chance != null && p.chance < 75) why.push("احتمال بازی " + p.chance + "٪");
        if (lowest[p.pos] === p) why.push("کمترین پیش‌بینی در پستش");
        if ((p.fdr3 || 0) >= 4) why.push("سه بازی سخت پیش رو");
        if (why.length) weak.push([p, why]);
      });
      var out = [];
      weak.forEach(function (w) {
        var p = w[0], why = w[1], sp = sellPrice(ctx, p.id, Math.round(p.price * 10)), budget = sp[0] + Math.round(bank), pt = PT[p.pos], pl = [];
        Object.keys(els).forEach(function (k) {
          var e = els[k];
          if (e.element_type !== pt || owned[e.id] || e.status !== "a" || e.now_cost > budget) return;
          var sh = teams[e.team].short_name;
          if ((cnt[sh] || 0) - (sh === p.team ? 1 : 0) >= 3) return;
          pl.push(e);
        });
        if (!pl.length) return;
        var best = maxBy(pl, scoreE), gain = rnd(scoreE(best) - scoreE(els[p.id]), 2);
        if (gain <= 0) return;
        var fx = (upcoming[best.team] || []).slice(0, 3);
        out.push({ out: p.name, out_team: p.team, sell_price: sp[0] / 10, sell_price_known: sp[1], "in": best.web_name, in_team: teams[best.team].short_name,
          price: best.now_cost / 10, ep_next: f(best.ep_next), form: f(best.form), next3: fx.map(function (x) { return x.opp + (x.home ? "(H)" : "(A)"); }),
          reason: why.join("، ") + " ← " + best.web_name + " با فرم " + pf(f(best.form)) + " و پیش‌بینی " + pf(f(best.ep_next)), gain: gain });
      });
      out = out.sort(by(function (x) { return x.gain; }, true)).slice(0, 3);
      out.forEach(function (s, i) { s.hit = (ftLeft == null || i < ftLeft) ? 0 : -4; s.worth_hit = s.hit === 0 || s.gain > 4; });
      S.transfers = out;
      S.transfers_note = ftLeft == null ? "تعداد انتقال رایگان دقیق معلوم نیست" : out.length > ftLeft ? ftLeft + " انتقال رایگان داری؛ بیشتر از آن هر انتقال ۴- امتیاز" : ftLeft + " انتقال رایگان داری";
    });
    safe(function () {
      var bn = squad.filter(function (p) { return !p.starter; }), gk = bn.filter(function (p) { return p.pos === "GK"; });
      var outf = bn.filter(function (p) { return p.pos !== "GK"; }).sort(by(function (p) { return fdrNext(p) != null && ok(p) ? p.ep_next : -1; }, true));
      var order = outf.map(function (p) { return p.name; }), txt = "ترتیب پیشنهادی نیمکت: " + order.join("، ");
      if (gk.length) txt += " (دروازه‌بان ذخیره: " + gk[0].name + ")";
      var starters = squad.filter(function (p) { return p.starter && p.pos !== "GK"; });
      if (outf.length && starters.length) {
        var top = outf[0], same = starters.filter(function (p) { return p.pos === top.pos; }), w = minBy(same.length ? same : starters, function (p) { return p.ep_next; });
        if (top.ep_next > w.ep_next + 1 && w.pos === top.pos) txt += "؛ بهتر است " + top.name + " به جای " + w.name + " بازی کند";
      }
      S.bench_order = txt; S.bench_order_list = order;
    });
    safe(function () {
      var n = [], doubt = squad.filter(function (p) { return p.status !== "a" || (p.chance != null && p.chance < 75); }).map(function (p) { return p.name; });
      if (doubt.length) n.push("وضعیت مشکوک: " + doubt.slice(0, 4).join("، ") + " — قبل از ددلاین چک کن");
      var blank = squad.filter(function (p) { return ngw && fdrNext(p) == null; }).map(function (p) { return p.name; });
      var dbl = squad.filter(function (p) { return fxNext(p).length > 1; }).map(function (p) { return p.name; });
      if (blank.length) n.push("بدون بازی در هفته بعد: " + blank.slice(0, 5).join("، "));
      if (dbl.length) n.push("دو بازی در هفته بعد: " + dbl.slice(0, 5).join("، "));
      var used = (history.chips || []).map(function (c) { return [c.name, c.event]; }), avail = [], stops = [];
      (bs.chips || []).forEach(function (c) {
        if (ngw && c.start_event <= ngw && ngw <= c.stop_event && !used.some(function (u) { return u[0] === c.name && c.start_event <= u[1] && u[1] <= c.stop_event; })) { avail.push(c.name); stops.push(c.stop_event); }
      });
      if (avail.length && n.length < 3) n.push("چیپ‌های استفاده‌نشده: " + avail.map(function (a) { return CHIP_FA[a] || a; }).join("، ") + " — تا هفته " + Math.min.apply(null, stops) + " وقت داری");
      S.notes = n.slice(0, 3); S.chips_available = avail;
    });
    return A;
  }

  /* ---------------------------------------------------------- fpl_ai.py */
  function bestXI(players, key) {
    var g = {}; PK.forEach(function (k) { g[k] = players.filter(function (p) { return p.pos === k; }).sort(by(key, true)); });
    var best = null;
    for (var d = 3; d < 6; d++) for (var m = 2; m < 6; m++) {
      var fw = 10 - d - m;
      if (fw < 1 || fw > 3 || g.GK.length < 1 || g.DEF.length < d || g.MID.length < m || g.FWD.length < fw) continue;
      var xi = g.GK.slice(0, 1).concat(g.DEF.slice(0, d), g.MID.slice(0, m), g.FWD.slice(0, fw)), s = sum(xi, key);
      if (!best || s > best[0]) best = [s, xi, d + "-" + m + "-" + fw, g.GK.slice(1, 2).concat(g.DEF.slice(d).concat(g.MID.slice(m), g.FWD.slice(fw)).sort(by(key, true)))];
    }
    return best;
  }
  function lineup(players, gi) {
    var k = function (p) { return p.pred[gi] || 0; }, b = bestXI(players, k);
    var caps = b[1].slice().sort(by(k, true)), exp = b[0] + (caps.length ? k(caps[0]) : 0);
    var nm = function (p) { return { id: p.id, name: p.name, team: p.team, pos: p.pos, pred: rnd(k(p), 2) }; };
    return { formation: b[2], xi: b[1].map(nm), captain: nm(caps[0]), vice: nm(caps[1]), bench: b[3].map(nm), exp_points: rnd(exp, 2) };
  }

  /* the server MILP: x = squad, s = XI per GW, c = captain per GW; k = exact number of new players (null = any) */
  function optimize(solve, cands, sqIds, sell, bank, weights, k) {
    var G = weights.map(function (w, i) { return i; }), vars = [], bins = [], cons = [], n = 0;
    var B = function (lb, ub) { return lb === ub ? { type: 5, lb: lb, ub: ub } : ub == null ? { type: 2, lb: lb, ub: 0 } : lb == null ? { type: 3, lb: 0, ub: ub } : { type: 4, lb: lb, ub: ub }; };
    var add = function (v, b) { cons.push({ name: "r" + (n++), vars: v, bnds: b }); };
    var X = function (p) { return "x" + p.id; }, Sv = function (p, g) { return "s" + p.id + "_" + g; }, Cv = function (p, g) { return "c" + p.id + "_" + g; };
    cands.forEach(function (p) {
      bins.push(X(p)); vars.push({ name: X(p), coef: sum(G, function (g) { return weights[g] * p.pred[g] * BENCH_W; }) });
      G.forEach(function (g) {
        bins.push(Sv(p, g), Cv(p, g));
        vars.push({ name: Sv(p, g), coef: weights[g] * p.pred[g] * (1 - BENCH_W) }, { name: Cv(p, g), coef: weights[g] * p.pred[g] });
      });
    });
    PK.forEach(function (pos) { add(cands.filter(function (p) { return p.pos === pos; }).map(function (p) { return { name: X(p), coef: 1 }; }), B(SQUAD_N[pos], SQUAD_N[pos])); });
    var tms = {}; cands.forEach(function (p) { tms[p.team] = 1; });
    Object.keys(tms).forEach(function (t) { add(cands.filter(function (p) { return p.team === t; }).map(function (p) { return { name: X(p), coef: 1 }; }), B(null, 3)); });
    var sellSum = 0; cands.forEach(function (p) { if (sqIds[p.id]) sellSum += sell[p.id]; });
    add(cands.map(function (p) { return { name: X(p), coef: sqIds[p.id] ? sell[p.id] : p.cost }; }), B(null, bank + sellSum));
    if (k != null) add(cands.filter(function (p) { return !sqIds[p.id]; }).map(function (p) { return { name: X(p), coef: 1 }; }), B(k, k));
    G.forEach(function (g) {
      add(cands.map(function (p) { return { name: Sv(p, g), coef: 1 }; }), B(11, 11));
      add(cands.map(function (p) { return { name: Cv(p, g), coef: 1 }; }), B(1, 1));
      PK.forEach(function (pos) { add(cands.filter(function (p) { return p.pos === pos; }).map(function (p) { return { name: Sv(p, g), coef: 1 }; }), B(XI_RANGE[pos][0], XI_RANGE[pos][1])); });
      cands.forEach(function (p) {
        add([{ name: Sv(p, g), coef: 1 }, { name: X(p), coef: -1 }], B(null, 0));
        add([{ name: Cv(p, g), coef: 1 }, { name: Sv(p, g), coef: -1 }], B(null, 0));
      });
    });
    var lp = { name: "fpl", objective: { direction: 2, name: "obj", vars: vars }, subjectTo: cons, binaries: bins, options: { msglev: 0, presol: true, tmlim: 30 } };
    return Promise.resolve(solve(lp)).then(function (r) {
      var res = r && r.result; if (!res || (res.status !== 5 && res.status !== 2)) return null;
      var v = res.vars, chosen = {}, xiW = 0;
      cands.forEach(function (p) { if (v[X(p)] > 0.5) chosen[p.id] = 1; });
      cands.forEach(function (p) { if (chosen[p.id]) G.forEach(function (g) { xiW += weights[g] * p.pred[g] * ((v[Sv(p, g)] > 0.5 ? 1 : 0) + (v[Cv(p, g)] > 0.5 ? 1 : 0)); }); });
      return { squad: chosen, objective: res.z, xi_weighted: xiW };
    });
  }
  function keys(o) { return Object.keys(o).map(Number); }
  function moves(chosen, squad, byId, sell) {
    var ids = {}; squad.forEach(function (p) { ids[p.id] = 1; });
    var ord = function (p) { return PK.indexOf(p.pos) * 1e5 + p.id; };   /* position, then id (same as fpl_ai.py _moves) */
    var outs = keys(ids).filter(function (i) { return !chosen[i]; }).map(function (i) { return byId[i]; }).sort(by(ord));
    var ins = keys(chosen).filter(function (i) { return !ids[i]; }).map(function (i) { return byId[i]; }).sort(by(ord));
    return outs.map(function (o) {
      var j = -1; for (var q = 0; q < ins.length; q++) if (ins[q].pos === o.pos) { j = q; break; }
      var i = j >= 0 ? ins.splice(j, 1)[0] : null;
      return { out: o.name, out_team: o.team, out_id: o.id, sell_price: sell[o.id] / 10, "in": i ? i.name : null, in_team: i ? i.team : null, in_id: i ? i.id : null,
        in_price: i ? i.price : null, gain3: i ? rnd(i.score3 - o.score3, 2) : null };
    });
  }
  function topKeep(list, ids) {
    var keep = {}; keys(ids).forEach(function (i) { keep[i] = 1; });
    PK.forEach(function (pos) { list.filter(function (p) { return p.pos === pos; }).sort(by(function (p) { return p.score3; }, true)).slice(0, 40).forEach(function (p) { keep[p.id] = 1; }); });
    return keep;
  }

  function myTeam(ctx, fpl, byId, allp, w) {
    var squad = fpl.squad.map(function (p) { var c = {}, q = byId[p.id]; for (var k in q) c[k] = q[k]; return c; });
    var bank = Math.round((fpl.bank || 0) * 10), ft = ((fpl.analysis || {}).suggestions || {}).free_transfers, ftLeft = ft && ft.left != null ? ft.left : 1;
    var sell = {}, known = {};
    squad.forEach(function (p) { var s = sellPrice(ctx, p.id, p.cost); sell[p.id] = s[0]; known[p.id] = s[1]; });
    var tc = {}, owned = {}; squad.forEach(function (p) { tc[p.team] = (tc[p.team] || 0) + 1; owned[p.id] = 1; });
    var players = squad.map(function (p) {
      return { id: p.id, name: p.name, team: p.team, pos: p.pos, price: p.price, sell_price: sell[p.id] / 10, sell_price_known: known[p.id],
        pred: p.pred, total5: p.total5, score3: rnd(p.score3, 2), ep_next: p.ep_next, own: p.own };
    });
    var positions = {}, sortedAll = allp.slice().sort(by(function (c) { return c.score3; }, true));
    PK.forEach(function (pos) {
      var mine = squad.filter(function (p) { return p.pos === pos; }).sort(by(function (p) { return p.score3; }, true)), weak = mine[mine.length - 1];
      var budget = sell[weak.id] + bank, ups = [];
      for (var i = 0; i < sortedAll.length && ups.length < 3; i++) {
        var c = sortedAll[i];
        if (c.pos !== pos || owned[c.id] || c.cost > budget || (tc[c.team] || 0) - (c.team === weak.team ? 1 : 0) >= 3) continue;
        ups.push({ id: c.id, name: c.name, team: c.team, price: c.price, pred: c.pred, total5: c.total5, gain3: rnd(c.score3 - weak.score3, 2) });
      }
      positions[pos] = { order: mine.map(function (p) { return p.name; }), pred3_sum: rnd(sum(mine, function (p) { return p.score3; }), 2),
        weakest: { id: weak.id, name: weak.name, team: weak.team, score3: rnd(weak.score3, 2), sell_price: sell[weak.id] / 10 }, upgrades: ups,
        note_fa: ups.length && ups[0].gain3 > 0 ? "ضعیف‌ترین حلقه: " + weak.name + "؛ بهترین جایگزین در بودجه: " + ups[0].name + " (+" + pf(ups[0].gain3) + " امتیاز وزنی در ۳ هفته)"
          : "ضعیف‌ترین حلقه: " + weak.name + "؛ جایگزین بهتری در بودجه نیست" };
    });
    return { mt: { entry_id: fpl.entry_id, bank: bank / 10, free_transfers: ftLeft, players: players, positions: positions, lineup_next: lineup(squad, 0) },
      squad: squad, sell: sell, bank: bank, ftLeft: ftLeft };
  }

  function runOptimizer(solve, allp, squad, sell, bank, ftLeft, byId, gws, w) {
    var ids = {}; squad.forEach(function (p) { ids[p.id] = 1; });
    var keep = topKeep(allp.filter(function (p) { return ids[p.id] || p.score3 > 1.0; }), ids);
    var cands = allp.filter(function (p) { return keep[p.id]; }).map(function (p) { var c = {}; for (var k in p) c[k] = p[k]; c.pred = p.pred.slice(0, w.length); return c; });
    var ks = ftLeft < 2 ? [0, 1, 2, ftLeft + 1] : [0, 1, 2, 3];
    ks = ks.filter(function (v, i) { return ks.indexOf(v) === i; }).sort(function (a, b) { return a - b; });
    var plans = [];
    return ks.reduce(function (pr, k) {
      return pr.then(function () {
        return optimize(solve, cands, ids, sell, bank, w, k).then(function (r) {
          if (!r) return;
          var hits = Math.max(0, k - ftLeft);
          var spent = sum(keys(r.squad).filter(function (i) { return !ids[i]; }), function (i) { return byId[i].cost; }) - sum(keys(ids).filter(function (i) { return !r.squad[i]; }), function (i) { return sell[i]; });
          plans.push({ transfers: k, hits: hits, hit_cost: HIT * hits, moves: moves(r.squad, squad, byId, sell), exp_points_weighted: rnd(r.xi_weighted, 2),
            net_weighted: rnd(r.xi_weighted - HIT * hits, 2), bank_after: rnd((bank - spent) / 10, 1), _squad: r.squad });
        });
      });
    }, Promise.resolve()).then(function () {
      var base = plans.filter(function (p) { return p.transfers === 0; })[0];
      if (!base) throw new Error("no base plan");
      plans.forEach(function (p) { p.gain_vs_roll = rnd(p.net_weighted - base.net_weighted, 2); });
      var free = plans.filter(function (p) { return p.hits === 0; }), bestFree = maxBy(free, function (p) { return p.net_weighted; }), rec = bestFree;
      plans.forEach(function (p) {
        if (p.hits && p.exp_points_weighted - bestFree.exp_points_weighted > HIT * p.hits && p.net_weighted > rec.net_weighted) rec = p;
      });
      var one = plans.filter(function (p) { return p.transfers === 1; })[0], why;
      if (rec.transfers >= 1 && rec.gain_vs_roll < 1.5 && ftLeft < 5) { rec = base; why = "سود انتقال کمتر از ۱٫۵ امتیاز است؛ انتقال رایگان را ذخیره کن"; }
      else if (rec.transfers === 0) why = "هیچ انتقالی سود معناداری ندارد؛ انتقال رایگان را ذخیره کن";
      else why = rec.transfers + " انتقال" + (rec.hits ? " با " + rec.hit_cost + "- امتیاز جریمه" : " رایگان") + "؛ سود خالص پیش‌بینی‌شده " + pf(rec.gain_vs_roll) + " امتیاز (وزنی، " + w.length + " هفته)";
      var res = { horizon: gws.slice(0, w.length), weights: w, free_transfers: ftLeft, bank: bank / 10,
        plans: plans.map(function (p) { var c = {}; for (var k in p) if (k !== "_squad") c[k] = p[k]; return c; }),
        recommended: { transfers: rec.transfers, hits: rec.hits, moves: rec.moves, gain_vs_roll: rec.gain_vs_roll, reason_fa: why },
        /* lineup for the no-hit plan (the site defaults to it; other plans are rebuilt on the device) */
        next_gw_lineup: lineup(keys((rec.hits ? bestFree : rec)._squad).map(function (i) { return byId[i]; }), 0),
        lineup_plan: { transfers: (rec.hits ? bestFree : rec).transfers, hits: (rec.hits ? bestFree : rec).hits } };
      if (rec.hits) {
        res.recommended.net_vs_best_free = rnd(rec.net_weighted - bestFree.net_weighted, 2);
        res.safe_alternative = { transfers: bestFree.transfers, moves: bestFree.moves, gain_vs_roll: bestFree.gain_vs_roll,
          note_fa: "بدون جریمه؛ اگر به پیش‌بینی مدل کاملاً مطمئن نیستی این برنامه کم‌ریسک‌تر است" };
      }
      if (one) res.best_single = one.moves.length ? one.moves[0] : null;
      return { res: res, recSquad: rec._squad };
    });
  }

  function chipHints(solve, ctx, squad, allp, sell, bank, byId, gws, w, opt, recSquad) {
    var bs = ctx.bs, used = (ctx.history.chips || []).map(function (c) { return [c.name, c.event]; }), nxt = gws[0], avail = [];
    (bs.chips || []).forEach(function (c) {
      if (c.start_event <= nxt && nxt <= c.stop_event && !used.some(function (u) { return u[0] === c.name && c.start_event <= u[1] && u[1] <= c.stop_event; }))
        avail.push({ name: c.name, name_fa: CHIP_FA[c.name] || c.name, expires_gw: c.stop_event });
    });
    var names = {}; avail.forEach(function (a) { names[a.name] = 1; });
    var team = keys(recSquad || (function () { var o = {}; squad.forEach(function (p) { o[p.id] = 1; }); return o; })()).map(function (i) { return byId[i]; });
    var hints = [], v, g, n;
    if (names.bboost) {
      var vals = gws.map(function (gg, gi) { var lu = lineup(team, gi); return [rnd(sum(lu.bench, function (b) { return b.pred; }), 2), gg]; });
      var best = vals.reduce(function (a, b) { return b[0] > a[0] || (b[0] === a[0] && b[1] > a[1]) ? b : a; });
      v = best[0]; g = best[1];
      hints.push({ chip: "bboost", best_gw: g, value: v, worth: v >= 12, by_gw: vals.map(function (x) { return { gw: x[1], bench_pts: x[0] }; }),
        note_fa: "بهترین هفته برای بنچ بوست: " + g + " (نیمکت ≈ " + pf(v) + " امتیاز)" + (v >= 12 ? "" : "؛ فعلاً ارزشش را ندارد (زیر ۱۲)") });
    }
    if (names["3xc"]) {
      var tv = gws.map(function (gg, gi) { var top = maxBy(team, function (p) { return p.pred[gi]; }); return [rnd(top.pred[gi], 2), gg, top.name]; });
      var b3 = tv.reduce(function (a, b) { return b[0] > a[0] || (b[0] === a[0] && (b[1] > a[1] || (b[1] === a[1] && b[2] > a[2]))) ? b : a; });
      v = b3[0]; g = b3[1]; n = b3[2];
      hints.push({ chip: "3xc", best_gw: g, player: n, value: v, worth: v >= 9,
        note_fa: "کاپیتان سه‌برابر: بهترین گزینه " + n + " در هفته " + g + " (≈" + pf(v) + " امتیاز)" + (v >= 9 ? "" : "؛ صبر کن تا هفته دوبل یا بازی خیلی آسان") });
    }
    var pr = Promise.resolve();
    if (names.wildcard || names.freehit) {
      var ids = {}; squad.forEach(function (p) { ids[p.id] = 1; });
      var keep = topKeep(allp, ids), cands = allp.filter(function (p) { return keep[p.id]; }).map(function (p) { var c = {}; for (var k in p) c[k] = p[k]; c.pred = p.pred.slice(0, w.length); return c; });
      var bestFt = null; (opt.plans || []).forEach(function (p) { if (p.hits === 0 && (bestFt == null || p.net_weighted > bestFt)) bestFt = p.net_weighted; });
      if (names.wildcard && bestFt != null) pr = pr.then(function () {
        return optimize(solve, cands, ids, sell, bank, w, null).then(function (r) {
          if (!r) return;
          var gain = rnd(r.xi_weighted - bestFt, 2), wc = avail.filter(function (a) { return a.name === "wildcard"; })[0];
          hints.push({ chip: "wildcard", gain3: gain, worth: gain >= 15, transfers: keys(r.squad).filter(function (i) { return !ids[i]; }).length, squad: keys(r.squad).sort(function (a, b) { return a - b; }), expires_gw: wc.expires_gw,
            note_fa: "وایلدکارت نسبت به بهترین برنامه با انتقال رایگان ≈ " + pf(gain) + " امتیاز وزنی در ۳ هفته سود دارد" + (gain >= 15 ? "؛ ارزش استفاده دارد" : "؛ فعلاً لازم نیست")
              + (wc.expires_gw - gws[0] <= 6 ? " (تا هفته " + wc.expires_gw + " منقضی می‌شود)" : "") });
        });
      });
      if (names.freehit) pr = pr.then(function () {
        var cur = lineup(team, 0).exp_points, c1 = cands.map(function (p) { var c = {}; for (var k in p) c[k] = p[k]; c.pred = [byId[p.id].pred[0]]; return c; });
        return optimize(solve, c1, ids, sell, bank, [1.0], null).then(function (r) {
          if (!r) return;
          var gain = rnd(r.xi_weighted - cur, 2);
          hints.push({ chip: "freehit", gw: gws[0], gain: gain, worth: gain >= 15, squad: keys(r.squad).sort(function (a, b) { return a - b; }), note_fa: "فری‌هیت در هفته " + gws[0] + " ≈ " + pf(gain) + " امتیاز بیشتر" + (gain >= 15 ? "؛ ارزشش را دارد" : "؛ برای هفته بلنک/دوبل نگهش دار") });
        });
      });
    }
    return pr.then(function () {
      var soon = avail.filter(function (a) { return a.expires_gw - nxt <= 5; });
      return { available: avail, hints: hints, expiry_note_fa: soon.length ? "چیپ‌های زیر تا هفته " + soon[0].expires_gw + " منقضی می‌شوند: " + soon.map(function (a) { return a.name_fa; }).join("، ") : null };
    });
  }

  /* prediction table from fpl_ai.json players[] (all players, pred per horizon GW) + bootstrap facts */
  function allPlayers(ctx, ai) {
    var gws = ai.gws || [], w = OPT_WEIGHTS.slice(0, gws.length), pred = {};
    (ai.players || []).forEach(function (p) { if (p && p.id != null) pred[p.id] = (p.pred || []).map(Number); });
    var allp = Object.keys(ctx.els).map(function (k) {
      var e = ctx.els[k], pr = (pred[e.id] || []).slice(0, gws.length); while (pr.length < gws.length) pr.push(0);
      return { id: e.id, name: e.web_name, team: ctx.teams[e.team].short_name, team_id: e.team, pos: POS[e.element_type], price: e.now_cost / 10, cost: e.now_cost,
        own: f(e.selected_by_percent), pred: pr, ep_next: f(e.ep_next), total5: rnd(sum(pr), 2), score3: sum(w, function (x, i) { return x * pr[i]; }) };
    });
    var byId = {}; allp.forEach(function (p) { byId[p.id] = p; });
    return { allp: allp, byId: byId, w: w, gws: gws };
  }

  function buildAi(solve, ctx, fpl, ai) {
    var P = allPlayers(ctx, ai), out = { rules: { max_ft: 1 + ((ctx.bs.game_settings || {}).max_extra_free_transfers != null ? +ctx.bs.game_settings.max_extra_free_transfers : 4), hit: HIT }, current_gw: ai.current_gw, next_gw: ai.next_gw, deadline: ai.deadline, gws: P.gws, model: ai.model, players: ai.players, generated_at: ai.generated_at, computed_at: new Date().toISOString() };
    var mt;
    try { mt = myTeam(ctx, fpl, P.byId, P.allp, P.w); out.my_team = mt.mt; }
    catch (ex) { out.my_team = { error: "my_team failed: " + ex }; return Promise.resolve({ out: out, P: P }); }
    var recSquad = null;
    return runOptimizer(solve, P.allp, mt.squad, mt.sell, mt.bank, mt.ftLeft, P.byId, P.gws, P.w).then(function (r) { out.optimizer = r.res; recSquad = r.recSquad; },
      function (ex) { out.optimizer = { error: "optimizer failed: " + ex }; })
      .then(function () { return chipHints(solve, ctx, mt.squad, P.allp, mt.sell, mt.bank, P.byId, P.gws, P.w, out.optimizer || {}, recSquad); })
      .then(function (c) { out.chips = c; }, function (ex) { out.chips = { error: "chips failed: " + ex }; })
      .then(function () { return { out: out, P: P }; });
  }

  /* mini-league rivals (fpl_ai.py league()); first page of standings (50) plus this team if it sits lower */
  function league(get, lid, me, curGw, P, myIds, meRow) {
    return get("/leagues-classic/" + lid + "/standings/").then(function (st) {
      var rows = ((st && st.standings) || {}).results || [];
      if (meRow && !rows.some(function (r) { return r.entry === me; })) rows = rows.concat([meRow]);
      return pool(rows, 6, function (r) {
        return Promise.all([get("/entry/" + r.entry + "/history/").catch(function () { return {}; }),
          get("/entry/" + r.entry + "/event/" + curGw + "/picks/").catch(function () { return { picks: [] }; })]).then(function (x) { return [r, x[0] || {}, x[1] || { picks: [] }]; });
      }).then(function (data) {
        var managers = [], owners = {}, capd = {}, byId = P.byId;
        data.filter(Boolean).forEach(function (d) {
          var r = d[0], h = d[1], pk = d[2], cur = h.current || [], last = cur[cur.length - 1] || {};
          var ids = (pk.picks || []).map(function (p) { return p.element; }).filter(function (i) { return byId[i]; });
          var cap = ((pk.picks || []).filter(function (p) { return p.is_captain; })[0] || {}).element;
          var team = ids.map(function (i) { return byId[i]; }), predNext = team.length === 15 ? lineup(team, 0).exp_points : null, isMe = r.entry === me;
          if (!isMe) { ids.forEach(function (i) { owners[i] = (owners[i] || 0) + 1; }); if (byId[cap]) capd[cap] = (capd[cap] || 0) + 1; }
          managers.push({ entry: r.entry, name: r.player_name, team_name: r.entry_name, rank: r.rank, last_rank: r.last_rank, total: r.total, gw_points: r.event_total,
            team_value: (last.value || 0) / 10, bank: (last.bank || 0) / 10, transfers_total: sum(cur, function (x) { return x.event_transfers || 0; }),
            chips_used: (h.chips || []).map(function (c) { return { name: c.name, gw: c.event }; }), active_chip: pk.active_chip || null,
            captain: byId[cap] ? byId[cap].name : null, pred_next: predNext, is_me: isMe });
        });
        managers.sort(by(function (m) { return m.rank; }));
        var nRiv = Math.max(1, managers.filter(function (m) { return !m.is_me; }).length), meM = managers.filter(function (m) { return m.is_me; })[0];
        var diffs = keys(myIds).filter(function (i) { return byId[i] && (owners[i] || 0) / nRiv <= 0.3; }).map(function (i) {
          return { name: byId[i].name, team: byId[i].team, rivals_owning: owners[i] || 0, pred_next: byId[i].pred[0], total5: byId[i].total5 };
        }).sort(by(function (d) { return d.total5; }, true));
        var threats = keys(owners).filter(function (i) { return !myIds[i] && owners[i] / nRiv >= 0.5; }).map(function (i) {
          return { name: byId[i].name, team: byId[i].team, pos: byId[i].pos, price: byId[i].price, rivals_owning: owners[i], pred_next: byId[i].pred[0], total5: byId[i].total5 };
        }).sort(by(function (d) { return d.total5; }, true)).slice(0, 6);
        var caps = {}; managers.forEach(function (m) { if (m.captain && !m.is_me) caps[m.captain] = (caps[m.captain] || 0) + 1; });
        var capsS = {}; Object.keys(caps).sort(function (a, b) { return caps[b] - caps[a]; }).forEach(function (k) { capsS[k] = caps[k]; });
        var ranked = managers.filter(function (m) { return m.pred_next != null; }).sort(by(function (m) { return m.pred_next; }, true));
        return { id: lid, name: (st.league || {}).name, gw: curGw, managers: managers, my_rank: meM ? meM.rank : null, rivals: nRiv, rival_captains: capsS,
          pred_next_order: ranked.map(function (m) { return m.name; }), differentials: { mine: diffs, threats: threats }, partial: !!(st.standings || {}).has_next,
          /* rivals only: id -> [owning, captaining] (same as fpl_ai.py league().ownership) */
          ownership: (function () { var o = {}; keys(owners).sort(function (a, b) { return owners[b] - owners[a]; }).forEach(function (i) { o[i] = [owners[i], capd[i] || 0]; }); return o; })(),
          note_fa: "پیش‌بینی هفته بعد هر مدیر = بهترین ترکیب و کاپیتان از ۱۵ بازیکن آخرش (بدون انتقال جدید)" };
      });
    });
  }

  /* everything for one team id. o: {get, solve, ai (fpl_ai.json), rich (player facts already on the page, by id)} */
  function build(id, o) {
    var get = o.get, ctx = { id: id, rich: o.rich || {}, recent: {}, summary: {} };
    return Promise.all([get("/bootstrap-static/"), get("/fixtures/?future=1"), get("/entry/" + id + "/"),
      get("/entry/" + id + "/history/").catch(function () { return {}; }), get("/entry/" + id + "/transfers/").catch(function () { return []; })]).then(function (r) {
      ctx.bs = r[0]; ctx.fixtures = r[1] || []; ctx.entry = r[2]; ctx.history = r[3] || {}; ctx.transfers = Array.isArray(r[4]) ? r[4] : [];
      ctx.teams = {}; ctx.bs.teams.forEach(function (t) { ctx.teams[t.id] = t; });
      ctx.els = {}; ctx.bs.elements.forEach(function (e) { ctx.els[e.id] = e; });
      var cur = ctx.bs.events.filter(function (e) { return e.is_current; })[0], gw = ctx.entry.current_event || (cur && cur.id);
      var picks = function (g) {
        return get("/entry/" + id + "/event/" + g + "/picks/").then(function (p) { return [g, p]; }, function (er) {
          if (g > 1) return get("/entry/" + id + "/event/" + (g - 1) + "/picks/").then(function (p) { return [g - 1, p]; });
          throw er;
        });
      };
      return picks(gw);
    }).then(function (k) {
      ctx.gw = k[0]; ctx.picks = k[1];
      var nxt = ctx.bs.events.filter(function (e) { return e.is_next; })[0], ids = (ctx.picks.picks || []).map(function (p) { return p.element; });
      ctx.transfers.forEach(function (t) { if (nxt && t.event === nxt.id && ids.indexOf(t.element_in) < 0) ids.push(t.element_in); });
      return Promise.all([get("/event/" + ctx.gw + "/live/").catch(function () { return null; }),
        pool(ids, 5, function (pid) { return get("/element-summary/" + pid + "/").then(function (s) { return [pid, s]; }); })]);
    }).then(function (r) {
      ctx.live = r[0];
      (r[1] || []).forEach(function (x) { if (x && x[1]) { ctx.summary[x[0]] = x[1]; ctx.recent[x[0]] = recentOf(ctx.teams, x[1]); } });
      var fpl = buildFpl(ctx);
      if (!o.ai || !(o.ai.players || []).length) return { fpl: fpl, ai: null, ctx: ctx };
      return buildAi(o.solve, ctx, fpl, o.ai).then(function (a) { return { fpl: fpl, ai: a.out, ctx: ctx, P: a.P }; });
    });
  }
  /* league for a built team (b = build() result) */
  function leagueFor(get, b, lid) {
    var e = b.ctx.entry, l = (((e.leagues || {}).classic) || []).filter(function (x) { return +x.id === +lid; })[0], my = {};
    b.fpl.squad.forEach(function (p) { my[p.id] = 1; });
    var meRow = l ? { entry: +b.fpl.entry_id, player_name: b.fpl.manager, entry_name: b.fpl.team_name, rank: l.entry_rank, last_rank: l.entry_last_rank,
      total: e.summary_overall_points, event_total: e.summary_event_points } : null;
    return league(get, +lid, +b.fpl.entry_id, b.ctx.gw, b.P || allPlayers(b.ctx, { gws: [], players: [] }), my, meRow);
  }

  var api = { build: build, league: leagueFor, _: { lineup: lineup, bestXI: bestXI, freeTransfers: freeTransfers, optimize: optimize } };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.FPLF = api;
})(typeof window !== "undefined" ? window : this);
