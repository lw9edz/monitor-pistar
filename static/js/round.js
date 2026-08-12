/* Plugin visual de ruedas DMR. El backend decide los estados y turnos. */
(function () {
  const byId = id => document.getElementById(id);
  const safe = value => String(value || '-').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));

  window.renderRound = function (state) {
    const wheel = byId('round-wheel'), data = state && state.round;
    if (!wheel || !data || !data.enabled || !data.visual_enabled || !data.active) { if (wheel) wheel.classList.remove('visible'); return; }
    const active = data.active_station || {}, people = data.participants || [], middle = Math.ceil(people.length / 2), nextStation = data.next_station || {}, transmitting = state.activity === 'tx';
    const person = (item, index) => `<span class="round-station${item.callsign === nextStation.callsign && item.dmr_id === nextStation.dmr_id ? ' next-turn' : ''}" style="--turn:${index}"><b class="turn-number">${index + 1}</b><span class="turn-call">${safe(item.callsign)}</span>${item.name && item.name !== 'Sin resolver' ? `<span class="turn-name"> · ${safe(item.name)}</span>` : ''}</span>`;
    const fallbackNext = people[0] || {};
    const next = data.next_station ? `${safe(data.next_station.callsign)} · ${safe(data.next_station.name)}` : fallbackNext.callsign ? `${safe(fallbackNext.callsign)} · ${safe(fallbackNext.name)}` : 'Sin próximo turno aún';
    const requests = (data.permission_requests || []).map(item => safe(item.callsign)).join(' · ');
    wheel.innerHTML = `<div class="round-wheel-head"><span>RUEDA DMR ACTIVA · VUELTA ${Number(data.round_number) || 2}</span><span>ORDEN DE TURNOS</span></div><div class="round-stage"><div class="round-ring">${people.slice(0, middle).map((item, index) => person(item, index)).join('')}</div><div class="round-center${transmitting ? ' transmitting' : ''}"><small>TRANSMITE AHORA</small><b>${safe(active.callsign)}</b><small>${safe(active.name)} · ID ${safe(active.dmr_id)}</small></div><div class="round-ring right">${people.slice(middle).map((item, index) => person(item, index + middle)).join('')}</div></div><div class="round-next"><small>PRÓXIMO TURNO PROBABLE</small><b>${next}</b></div>${requests ? `<div class="round-requests">SOLICITUDES DE PERMISO: ${requests}</div>` : ''}`;
    wheel.classList.add('visible');
    wheel.classList.toggle('flowing', transmitting);
    requestAnimationFrame(() => { const card = byId('active-contact'); if (card) card.style.display = 'none'; });
  };

  function createDisplay() { const area = byId('transmission-area'); if (area && !byId('round-wheel')) area.insertAdjacentHTML('beforeend', '<section id="round-wheel" class="round-wheel" aria-live="polite"></section>'); }
  function showSettings() { if (window.openSettingsPanel) window.openSettingsPanel('round-subpanel'); else { document.querySelector('.settings-grid').style.display = 'none'; document.querySelectorAll('[id$="-subpanel"]').forEach(panel => panel.style.display = 'none'); byId('round-subpanel').style.display = 'block'; } }
  async function loadConfig() { const c = await (await fetch('/api/config')).json(); byId('round-enabled').checked = Boolean(c.round_enabled); byId('round-visual-enabled').checked = Boolean(c.round_visual_enabled); byId('round-window').value = c.round_window_seconds || 600; byId('round-minimum').value = c.round_min_participants || 3; byId('round-grace').value = c.round_grace_seconds || 180; byId('round-idle').value = c.round_idle_seconds || 600; }
  function createSettings() {
    const controls = byId('settings-main').parentElement;
    controls.insertAdjacentHTML('beforeend', '<button type="button" id="settings-round" class="secondary">Rueda DMR</button>');
    byId('settings').insertAdjacentHTML('beforeend', `<section id="round-subpanel" class="card" style="display:none;max-width:680px"><form id="round-form"><h2>Rueda DMR</h2><p class="result">Se activa al completar dos vueltas de tres o más estaciones. El análisis vive en el backend.</p><label style="display:flex;align-items:center;gap:9px"><input id="round-enabled" type="checkbox" style="width:auto;margin:0"> Habilitar detector de ruedas</label><label style="display:flex;align-items:center;gap:9px"><input id="round-visual-enabled" type="checkbox" style="width:auto;margin:0"> Mostrar rueda en Dashboard</label><div class="two"><label>Ventana de análisis (segundos)<input id="round-window" type="number" min="60" max="3600" value="600"></label><label>Participantes mínimos<input id="round-minimum" type="number" min="3" max="50" value="3"></label></div><div class="two"><label>Período de gracia (segundos)<input id="round-grace" type="number" min="15" max="3600" value="180"></label><label>Inactividad para disolver (segundos)<input id="round-idle" type="number" min="60" max="7200" value="600"></label></div><div class="actions"><button type="submit">Guardar rueda DMR</button><button type="button" id="round-simulate" class="secondary">Simular logs</button><button type="button" id="round-reset" class="secondary">Desactivar simulación</button></div><p id="round-result" class="result"></p></form></section>`);
    byId('settings-round').onclick = async () => { await loadConfig(); showSettings(); };
    byId('round-form').onsubmit = async event => { event.preventDefault(); const c = await (await fetch('/api/config')).json(); c.round_enabled=byId('round-enabled').checked; c.round_visual_enabled=byId('round-visual-enabled').checked; c.round_window_seconds=Number(byId('round-window').value); c.round_min_participants=Number(byId('round-minimum').value); c.round_grace_seconds=Number(byId('round-grace').value); c.round_idle_seconds=Number(byId('round-idle').value); const result=await (await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(c)})).json(); byId('round-result').textContent=result.ok?'Configuración de rueda guardada.':(result.error||'No se pudo guardar.'); if(result.ok){ await window.refresh?.(); document.querySelector('.tab[data-tab="dashboard"]').click(); } };
    byId('round-simulate').onclick = async () => { const result=await (await fetch('/api/round/simulate',{method:'POST'})).json(); byId('round-result').textContent=result.ok?'Rueda simulada: tres estaciones, dos vueltas.':result.error; if(result.ok){ window.renderRound({round:result.round}); document.querySelector('.tab[data-tab="dashboard"]').click(); } };
    byId('round-reset').onclick = async () => { await fetch('/api/round/reset',{method:'POST'}); byId('round-result').textContent='Simulación desactivada. Vuelve el monitoreo real.'; window.renderRound({round:{}}); };
    // Este subpanel no debe quedar abierto al navegar por otra configuración.
    document.addEventListener('click', event => {
      const panel = byId('round-subpanel');
      if (!panel || event.target.closest('#round-subpanel, #settings-round')) return;
      if (event.target.closest('#settings button, .tab')) panel.style.display = 'none';
    });
  }
  createDisplay(); createSettings();
})();
