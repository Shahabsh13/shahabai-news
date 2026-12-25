(function(){
  'use strict';
  var TEAMS=[
    ['ARS','Arsenal','#d94c5c'],['AVL','Aston Villa','#6b4d8e'],['BOU','Bournemouth','#b93746'],['BRE','Brentford','#d84b43'],['BHA','Brighton','#3d78b5'],['COV','Coventry City','#2f5794'],['CHE','Chelsea','#3475b9'],['CRY','Crystal Palace','#3f5d9b'],['EVE','Everton','#2d55a0'],['FUL','Fulham','#84929a'],['LEE','Leeds United','#e1bd47'],['LIV','Liverpool','#d23f48'],['MCI','Manchester City','#55a8c5'],['MUN','Manchester United','#d84d45'],['NEW','Newcastle','#59646f'],['NFO','Nottingham Forest','#d85b4d'],['SUN','Sunderland','#e45042'],['TOT','Tottenham','#7b8eb1'],['HUL','Hull City','#e5a53a'],['IPS','Ipswich Town','#3d75b3']
  ].map(function(t,i){return {code:t[0],name:t[1],color:t[2],rank:i+1};});
  var POS={GK:'Goalkeepers',DEF:'Defenders',MID:'Midfielders',FWD:'Forwards'};
  var players=[], detailById={}, view='teams', query='', selectedTeam=null, position='ALL', selectedPlayer=null;
  var $=function(s){return document.querySelector(s)}, $$=function(s){return Array.prototype.slice.call(document.querySelectorAll(s))};
  function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
  function team(code){return TEAMS.find(function(t){return t.code===code})||{code:code,name:code,color:'#527866'};}
  function badge(t,large){return '<span class="club-badge'+(large?' large':'')+'" style="--badge:'+t.color+'">'+esc(t.code)+'</span>'}
  function norm(v){return String(v||'').toLowerCase().replace(/[.\-']/g,' ')}
  function renderTeams(){
    var q=norm(query), list=TEAMS.filter(function(t){return !q||norm(t.name+' '+t.code).indexOf(q)>-1});
    $('#team-grid').innerHTML=list.map(function(t){var count=players.filter(function(p){return p.team===t.code}).length;return '<button class="team-card" type="button" data-team="'+t.code+'">'+
      '<div class="team-top">'+badge(t)+'<span class="team-rank">PL · '+String(t.rank).padStart(2,'0')+'</span></div><h3>'+esc(t.name)+'</h3><div class="team-foot"><span><b>'+count+'</b> players</span><span>View squad&nbsp; ↗</span></div></button>'}).join('');
    $('#result-count').textContent=list.length+' teams';
    $('#empty-state').hidden=!!list.length;
  }
  function renderPlayers(){
    var q=norm(query), list=players.filter(function(p){var t=team(p.team);return !q||norm((p.name||'')+' '+p.team+' '+t.name).indexOf(q)>-1});
    list.sort(function(a,b){return (b.total5||0)-(a.total5||0)});
    $('#player-grid').innerHTML=list.slice(0,120).map(function(p){var t=team(p.team);return '<article class="player-card" tabindex="0" role="button" data-player="'+p.id+'">'+badge(t)+'<div class="player-main"><strong>'+esc(p.name)+'</strong><span>'+esc(t.name)+' · '+esc(POS[p.pos]||p.pos)+'</span></div><span class="player-metric">£'+Number(p.price||0).toFixed(1)+'<br><small>'+Number(p.total_points||0)+' pts</small></span></article>'}).join('');
    $('#result-count').textContent=(list.length>120?'120+':list.length)+' players';
    $('#empty-state').hidden=!!list.length;
  }
  function render(){
    var teams=view==='teams';$('#team-grid').hidden=!teams;$('#player-grid').hidden=teams;$('#results-title').textContent=teams?(query?'Team results':'All teams'):(query?'Player results':'All players');$('#results-kicker').textContent=query?'SEARCH RESULTS':'PREMIER LEAGUE';teams?renderTeams():renderPlayers();
  }
  function openTeam(code){selectedTeam=team(code);position='ALL';$('#modal-title').textContent=selectedTeam.name;$('#modal-badge').outerHTML=badge(selectedTeam,true).replace('class="club-badge large"','id="modal-badge" class="club-badge large"');$('#modal-meta').textContent='Premier League · '+players.filter(function(p){return p.team===code}).length+' players';$$('.position-tab').forEach(function(b){b.classList.toggle('active',b.dataset.position==='ALL')});renderSquad();$('#squad-modal').hidden=false;document.body.style.overflow='hidden';}
  function renderSquad(){var list=players.filter(function(p){return p.team===selectedTeam.code&&(position==='ALL'||p.pos===position)}).sort(function(a,b){return ['GK','DEF','MID','FWD'].indexOf(a.pos)-['GK','DEF','MID','FWD'].indexOf(b.pos)||(a.name||'').localeCompare(b.name||'')});var html='',last='';list.forEach(function(p){if(position==='ALL'&&last!==p.pos){last=p.pos;html+='<div class="position-label">'+POS[p.pos].toUpperCase()+'</div>'}html+='<div class="squad-player" tabindex="0" role="button" data-player="'+p.id+'">'+badge(team(p.team))+'<div><strong>'+esc(p.name)+'</strong><small>'+esc(p.pos)+' · '+Number(p.total_points||0)+' pts</small></div><span class="price">£'+Number(p.price||0).toFixed(1)+'</span></div>'});$('#squad-list').innerHTML=html||'<p class="empty-state">No players found.</p>';}
  function closeModal(){$('#squad-modal').hidden=true;document.body.style.overflow='';}
  function fixtureClass(n){return n>=4?'fixture--hard':n===3?'fixture--mid':'fixture--easy';}
  function openPlayer(id){
    var p=detailById[id]||players.find(function(x){return String(x.id)===String(id)}); if(!p)return; selectedPlayer=p; var t=team(p.team);
    $('#player-modal-title').textContent=p.name; $('#player-modal-badge').outerHTML=badge(t,true).replace('class="club-badge large"','id="player-modal-badge" class="club-badge large"'); $('#player-modal-meta').textContent=t.name+' · '+p.pos;
    var status=$('#player-status'), news=p.news||''; status.hidden=!news; status.classList.toggle('is-doubt',p.status==='d'); status.textContent=news||'';
    var stats=[['Form',p.form||0],['Total points',p.total_points||0],['Minutes',p.minutes||0],['Goals',p.goals||0],['Assists',p.assists||0],['Clean sheets',p.clean_sheets||0],['Bonus',p.bonus||0],['Selected by',Number(p.selected_by||0).toFixed(1)+'%']];
    $('#player-stats').innerHTML=stats.map(function(x){return '<div class="stat-item"><strong>'+esc(x[1])+'</strong><span>'+x[0]+'</span></div>'}).join('');
    var fx=p.fixtures||[]; $('#fixture-caption').textContent=fx.length?'Next '+fx.length:'No fixtures'; $('#player-fixtures').innerHTML=fx.map(function(f){return '<div class="fixture '+fixtureClass(+f.difficulty||3)+'"><small>GW '+esc(f.gw)+'</small><b>'+esc(f.opponent)+'</b><em>'+(f.home?'HOME':'AWAY')+'</em></div>'}).join('')||'<p class="empty-state">No upcoming fixtures.</p>';
    $('#player-modal').hidden=false;document.body.style.overflow='hidden';
  }
  function closePlayer(){ $('#player-modal').hidden=true; document.body.style.overflow=''; }
  function load(){Promise.all([fetch('data/fpl_ai.json',{cache:'no-cache'}).then(function(r){return r.json()}),fetch('data/fpl.json',{cache:'no-cache'}).then(function(r){return r.json()}).catch(function(){return {}}),fetch('data/fpl_details.json',{cache:'no-cache'}).then(function(r){return r.json()}).catch(function(){return {players:[]}})]).then(function(data){players=Array.isArray(data[0].players)?data[0].players:[];var squad=(data[1].squad||[]), byId={};squad.forEach(function(p){byId[p.id]=p});(data[2].players||[]).forEach(function(p){detailById[p.id]=p});players=players.map(function(p){return Object.assign({},p,detailById[p.id]||{},byId[p.id]||{})});$('#player-count').textContent=players.length;render()}).catch(function(){$('#empty-state').hidden=false;$('#empty-state').textContent='Fantasy data could not be loaded.'});}
  $('#fantasy-search').addEventListener('input',function(e){query=e.target.value.trim();render()});$$('.view-button').forEach(function(b){b.addEventListener('click',function(){view=b.dataset.view;$$('.view-button').forEach(function(x){x.classList.toggle('active',x===b)});render()})});$('#team-grid').addEventListener('click',function(e){var b=e.target.closest('[data-team]');if(b)openTeam(b.dataset.team)});$('#player-grid').addEventListener('click',function(e){var b=e.target.closest('[data-player]');if(b)openPlayer(b.dataset.player)});$('#squad-list').addEventListener('click',function(e){var b=e.target.closest('[data-player]');if(b)openPlayer(b.dataset.player)});$$('.position-tab').forEach(function(b){b.addEventListener('click',function(){position=b.dataset.position;$$('.position-tab').forEach(function(x){x.classList.toggle('active',x===b)});renderSquad()})});$('#modal-close').addEventListener('click',closeModal);$('#squad-modal').addEventListener('click',function(e){if(e.target.id==='squad-modal')closeModal()});$('#player-modal-close').addEventListener('click',closePlayer);$('#player-modal').addEventListener('click',function(e){if(e.target.id==='player-modal')closePlayer()});document.addEventListener('keydown',function(e){if(e.key==='Escape'){closeModal();closePlayer()}if(e.key==='/'&&!/input|textarea/i.test(document.activeElement.tagName)){e.preventDefault();$('#fantasy-search').focus()}});load();
})();
