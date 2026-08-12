/* Configuración del registro local de últimas diez estaciones. */
(function () {
  const $id = id => document.getElementById(id);
  async function showPanel() {
    const config = await (await fetch('/api/config')).json();
    $id('station-registry-enabled').checked = Boolean(config.station_registry_enabled);
    if (window.openSettingsPanel) window.openSettingsPanel('station-registry-subpanel');
    else {
      document.querySelector('.settings-grid').style.display = 'none';
      document.querySelectorAll('[id$="-subpanel"]').forEach(panel => panel.style.display = 'none');
      $id('station-registry-subpanel').style.display = 'block';
    }
  }
  function setup() {
    const controls = $id('settings-main').parentElement;
    controls.insertAdjacentHTML('beforeend', '<button type="button" id="settings-station-registry" class="secondary">Registro estaciones</button>');
    $id('settings').insertAdjacentHTML('beforeend', '<section id="station-registry-subpanel" class="card" style="display:none;max-width:680px"><form id="station-registry-form"><h2>Registro de estaciones</h2><p class="result">Guarda localmente las últimas 10 estaciones. Consulta RadioID para completar país y descarga la bandera PNG sólo si falta en <b>banderas</b>.</p><label style="display:flex;align-items:center;gap:9px"><input id="station-registry-enabled" type="checkbox" style="width:auto;margin:0"> Activar registro, consulta de país y caché de banderas</label><div class="actions"><button type="submit">Guardar registro</button><button type="button" id="station-registry-refresh" class="secondary">Actualizar banderas ahora</button></div><p id="station-registry-result" class="result"></p></form></section>');
    const form = $id('station-registry-form');
    form.querySelector('.actions').insertAdjacentHTML('beforebegin', '<label>Estaciones a guardar<input id="station-registry-limit" type="number" min="1" max="100" value="10"></label><p id="station-registry-count" class="result"></p><p class="result"><a href="/registro-estaciones" target="_blank" rel="noopener noreferrer">Ver estaciones registradas y actualizar banderas</a></p><p class="result"><a href="/registro-banderas" target="_blank" rel="noopener noreferrer">Ver registro de banderas creadas</a></p>');
    $id('settings-station-registry').onclick = async () => { await showPanel(); const state=await (await fetch('/api/state?limit=1')).json(),info=state.station_registry_status||{};$id('station-registry-limit').value=info.limit||10;$id('station-registry-count').textContent=`${info.count||0} estaciones guardadas · ${info.pending_flags||0} sin bandera asignada.`; };
    $id('station-registry-form').onsubmit = async event => {
      event.preventDefault();
      const config = await (await fetch('/api/config')).json();
      config.station_registry_enabled = $id('station-registry-enabled').checked;
      config.station_registry_limit = Number($id('station-registry-limit').value);
      const result = await (await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(config)})).json();
      $id('station-registry-result').textContent = result.ok ? 'Registro guardado.' : (result.error || 'No se pudo guardar.');
      if (result.ok) document.querySelector('.tab[data-tab="dashboard"]').click();
    };
    $id('station-registry-refresh').onclick = async () => {
      const result = await (await fetch('/api/station-registry/refresh', {method:'POST'})).json();
      const errors = Object.entries(result.errors || {}).map(([country, detail]) => `${country}: ${detail}`).join(' | ');
      $id('station-registry-result').textContent = [result.message || 'No se pudo actualizar.', errors].filter(Boolean).join(' - ');
    };
    document.addEventListener('click', event => {
      if (event.target.closest('#station-registry-subpanel, #settings-station-registry')) return;
      if (event.target.closest('#settings button, .tab')) $id('station-registry-subpanel').style.display = 'none';
    });
  }
  setup();
})();
