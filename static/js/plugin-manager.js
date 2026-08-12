/* Panel y ciclo de vida de los plugins integrados del monitor. */
(function () {
  const $ = selector => document.querySelector(selector);
  const endpoint = id => `/api/plugins/${encodeURIComponent(id)}`;
  let plugins = [];

  async function request(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'No se pudo actualizar el plugin.');
    return data;
  }

  function featureNodes(pluginId) {
    return {
      ponchos: ['#settings-poncho', '#poncho-subpanel', '#poncho-message', '#ranking', '#settings-ranking', '#ranking-subpanel'],
      listening: ['#settings-listening', '#listening-subpanel', '#listening'],
      station_registry: ['#settings-station-registry', '#station-registry-subpanel'],
      dmr_round: ['#settings-round', '#round-subpanel', '#round-wheel'],
      clocks: ['#settings-clock', '#clock-subpanel'],
      identity: ['#settings-identity', '#identity-subpanel'],
      alerts: ['#settings-alerts', '#alerts-subpanel'],
      tg_activity: ['#settings-tg-activity', '#tg-activity-subpanel', '#tg-activity'],
    }[pluginId] || [];
  }

  function applyFeatureVisibility() {
    plugins.forEach(plugin => {
      if (plugin.installed && plugin.enabled) return;
      featureNodes(plugin.id).forEach(selector => $(selector)?.remove());
      if (plugin.id === 'clocks') {
        const clock = $('#clock-box');
        if (clock) clock.style.display = 'none';
      }
    });
  }

  function card(plugin) {
    const state = !plugin.installed ? 'No instalado' : plugin.enabled ? 'Activo' : 'Inactivo';
    const actions = !plugin.installed
      ? `<button data-action="install" data-plugin="${plugin.id}">Instalar</button>`
      : `<button class="secondary" data-action="toggle" data-plugin="${plugin.id}">${plugin.enabled ? 'Desactivar' : 'Activar'}</button><button class="secondary" data-action="uninstall" data-plugin="${plugin.id}">Desinstalar</button>`;
    const detail = plugin.external ? ` · externo v${plugin.version || '1.0.0'}` : '';
    const error = plugin.load_error ? `<p class="plugin-error">No se cargó: ${plugin.load_error}</p>` : '';
    return `<article class="plugin-card"><div class="plugin-badge">${plugin.icon}</div><div class="plugin-copy"><div class="plugin-heading"><h3>${plugin.name}</h3><span class="plugin-state ${plugin.installed && plugin.enabled ? 'active' : ''}">${state}${detail}</span></div><p>${plugin.description}</p>${error}</div><div class="plugin-actions">${actions}</div></article>`;
  }

  function renderPanel() {
    const list = $('#plugin-list');
    if (list) list.innerHTML = plugins.map(card).join('');
  }

  function openPanel() {
    if (window.openSettingsPanel) window.openSettingsPanel('plugins-subpanel');
    else {
      $('.settings-grid').style.display = 'none';
      document.querySelectorAll('[id$="-subpanel"]').forEach(panel => panel.style.display = 'none');
      $('#plugins-subpanel').style.display = 'block';
    }
    renderPanel();
  }

  function mount() {
    const settings = $('#settings');
    const controls = $('#settings-main')?.parentElement;
    if (!settings || !controls || $('#settings-plugins')) return;
    controls.insertAdjacentHTML('beforeend', '<button type="button" id="settings-plugins" class="secondary">Plugins</button>');
    settings.insertAdjacentHTML('beforeend', '<section id="plugins-subpanel" class="card plugins-panel" style="display:none"><div class="plugin-panel-head"><div><p class="eyebrow">SISTEMA MODULAR</p><h2>Plugins</h2></div><p>Activá, desactivá o reinstalá las funciones incluidas. Desinstalar no borra datos ni configuraciones.</p></div><form id="plugin-upload-form" class="plugin-upload"><label>Instalar paquete de plugin (.zip)<input id="plugin-package" name="package" type="file" accept=".zip,application/zip" required></label><button type="submit">Instalar plugin</button><small>El paquete se guarda en <b>plugins/&lt;id&gt;</b>. El backend se carga al reiniciar el monitor.</small></form><div id="plugin-list" class="plugin-list"></div><p id="plugins-result" class="result"></p></section>');
    $('#settings-plugins').onclick = openPanel;
    settings.addEventListener('click', async event => {
      const button = event.target.closest('[data-plugin][data-action]');
      if (!button) return;
      const plugin = plugins.find(item => item.id === button.dataset.plugin);
      if (!plugin) return;
      button.disabled = true;
      try {
        const action = button.dataset.action;
        const url = action === 'toggle' ? `${endpoint(plugin.id)}/${plugin.enabled ? 'disable' : 'enable'}` : `${endpoint(plugin.id)}/${action}`;
        await request(url, {method: 'POST'});
        $('#plugins-result').textContent = 'Plugin actualizado. Recargando el panel…';
        window.location.reload();
      } catch (error) {
        $('#plugins-result').textContent = error.message;
        button.disabled = false;
      }
    });
    $('#plugin-upload-form').onsubmit = async event => {
      event.preventDefault();
      const file = $('#plugin-package').files[0];
      if (!file) return;
      const button = event.currentTarget.querySelector('button');
      button.disabled = true;
      try {
        const result = await request('/api/plugins/upload', {method: 'POST', body: new FormData(event.currentTarget)});
        plugins.push(result.plugin);
        renderPanel();
        $('#plugins-result').textContent = result.message;
        event.currentTarget.reset();
      } catch (error) {
        $('#plugins-result').textContent = error.message;
      } finally {
        button.disabled = false;
      }
    };
    document.querySelectorAll('.tab, #settings button').forEach(button => button.addEventListener('click', event => {
      if (event.target.id !== 'settings-plugins') $('#plugins-subpanel').style.display = 'none';
    }));
    applyFeatureVisibility();
  }

  function ready() {
    const source = window.MonitorPluginsReady || request('/api/plugins').then(data => data.plugins || []);
    window.MonitorPluginsReady = source.then(items => {
      plugins = items;
      window.MonitorPluginStates = Object.fromEntries(plugins.map(plugin => [plugin.id, Boolean(plugin.installed && plugin.enabled)]));
      return plugins;
    });
    window.MonitorPluginsReady.then(() => {
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once: true});
      else mount();
    });
  }

  ready();
})();
