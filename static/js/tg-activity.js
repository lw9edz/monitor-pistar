/* Registro de actividad persistente agrupado por TG y tiempo de transmisión. */
(function () {
  const $ = selector => document.querySelector(selector);
  const seconds = value => {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    const hours = Math.floor(total / 3600), minutes = Math.floor((total % 3600) / 60), rest = total % 60;
    return hours ? `${hours}h ${String(minutes).padStart(2, '0')}m` : `${minutes}m ${String(rest).padStart(2, '0')}s`;
  };
  const date = value => value ? new Date(value).toLocaleString('es-AR', {dateStyle:'short', timeStyle:'short'}) : 'sin datos';

  window.renderTGActivity = state => {
    const box = $('#tg-activity');
    if (!box) return;
    box.style.display = state.tg_activity_enabled ? 'block' : 'none';
    if (!state.tg_activity_enabled) return;
    const activity = state.tg_activity || {};
    const rows = (activity.rows || []).map((row, index) => `<div class="ranking-row"><b>${index + 1}. ${row.callsign || row.dmr_id}</b><span>${row.name || row.dmr_id || 'Sin identificar'} · ${row.transmissions} TX hoy · ${seconds(row.total_seconds)}</span></div>`).join('') || '<span>Se necesitan dos TX de una estación en este TG para iniciar el seguimiento.</span>';
    box.innerHTML = `<h3 style="margin:0 0 10px">Actividad por TG</h3><p class="result" style="margin:0 0 10px">TG ${activity.talkgroup || state.talkgroup || '—'} · activo hace ${seconds(activity.active_for_seconds)} · ${activity.qualified_stations || 0} estación(es) en seguimiento</p>${rows}`;
  };

  async function loadReport() {
    const period = $('#tg-activity-period').value, talkgroup = $('#tg-activity-talkgroup').value;
    const response = await fetch(`/api/tg-activity?period=${encodeURIComponent(period)}&talkgroup=${encodeURIComponent(talkgroup)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'No se pudo leer el registro.');
    const select = $('#tg-activity-talkgroup'), current = select.value;
    select.innerHTML = '<option value="">Todos los TG</option>' + (data.talkgroups || []).map(tg => `<option value="${tg}">TG ${tg}</option>`).join('');
    select.value = current || talkgroup;
    const rows = (data.rows || []).map((row, index) => `<tr><td>${index + 1}</td><td>${row.callsign || row.dmr_id}</td><td>${row.name || '—'}</td><td>${row.talkgroup}</td><td>${row.transmissions}</td><td>${seconds(row.total_seconds)}</td><td>${date(row.first_seen)}</td><td>${date(row.last_seen)}</td></tr>`).join('') || '<tr><td colspan="8">Aún no hay estaciones que cumplan el mínimo de dos TX.</td></tr>';
    $('#tg-activity-results').innerHTML = `<p class="result">${data.events || 0} TX guardadas · ${data.qualified_stations || 0} estaciones habilitadas · seguimiento desde ${date(data.first_seen)} · último acceso ${date(data.last_seen)}</p><div style="overflow:auto"><table class="station-table"><thead><tr><th>#</th><th>Estación</th><th>Nombre</th><th>TG</th><th>TX</th><th>Tiempo TX</th><th>Inicio</th><th>Último acceso</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function setup() {
    const controls = $('#settings-main')?.parentElement, settings = $('#settings'), history = $('#history-area');
    if (!controls || !settings || !history || $('#settings-tg-activity')) return;
    controls.insertAdjacentHTML('beforeend', '<button type="button" id="settings-tg-activity" class="secondary">Actividad por TG</button>');
    settings.insertAdjacentHTML('beforeend', '<section id="tg-activity-subpanel" class="card" style="display:none;max-width:1050px"><h2>Actividad por TG</h2><p class="result">El registro se conserva aunque desactives el plugin. Una estación aparece al completar al menos dos TX en el mismo TG.</p><div class="two"><label>Período<select id="tg-activity-period"><option value="hour">Hora actual</option><option value="day" selected>Día actual</option><option value="week">Semana actual</option><option value="month">Mes actual</option><option value="year">Año actual</option></select></label><label>Talkgroup<select id="tg-activity-talkgroup"><option value="">Todos los TG</option></select></label></div><div class="actions"><button type="button" id="tg-activity-load" class="secondary">Actualizar consulta</button><button type="button" id="tg-activity-clear-tg" class="secondary">Borrar TG seleccionado</button><button type="button" id="tg-activity-clear-all" class="secondary">Borrar todo el registro</button></div><div id="tg-activity-results"></div></section>');
    history.insertAdjacentHTML('beforeend', '<section id="tg-activity" class="card" style="display:none;margin:16px 0"></section>');
    $('#settings-tg-activity').onclick = async () => { window.openSettingsPanel('tg-activity-subpanel'); try { await loadReport(); } catch (error) { $('#tg-activity-results').textContent = error.message; } };
    $('#tg-activity-load').onclick = () => loadReport().catch(error => { $('#tg-activity-results').textContent = error.message; });
    $('#tg-activity-clear-tg').onclick = async () => { const talkgroup = $('#tg-activity-talkgroup').value; if (!talkgroup) { $('#tg-activity-results').textContent = 'Elegí un TG para borrar sólo ese registro.'; return; } if (!confirm(`¿Borrar definitivamente el registro del TG ${talkgroup}?`)) return; const data = await (await fetch('/api/tg-activity/clear', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({talkgroup})})).json(); $('#tg-activity-results').textContent = `Se borraron ${data.removed || 0} TX del TG ${talkgroup}.`; await loadReport(); };
    $('#tg-activity-clear-all').onclick = async () => { if (!confirm('¿Borrar definitivamente todos los registros de actividad por TG?')) return; const data = await (await fetch('/api/tg-activity/clear', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({})})).json(); $('#tg-activity-results').textContent = `Se borraron ${data.removed || 0} TX.`; await loadReport(); };
  }
  setup();
})();
