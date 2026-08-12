/* Ayuda breve del sistema, integrada como submenú de Configuración. */
(function () {
  const $id = id => document.getElementById(id);
  function showHelp() {
    document.querySelector('.settings-grid').style.display = 'none';
    document.querySelectorAll('[id$="-subpanel"]').forEach(panel => panel.style.display = 'none');
    $id('help-subpanel').style.display = 'block';
  }
  function setup() {
    const controls = $id('settings-main').parentElement;
    controls.insertAdjacentHTML('beforeend', '<button type="button" id="settings-help" class="secondary">Ayuda</button>');
    $id('settings').insertAdjacentHTML('beforeend', `<section id="help-subpanel" class="card help-panel" style="display:none;max-width:760px"><h2>Ayuda rápida</h2><p class="result">El monitor lee la actividad de Pi-Star, identifica estaciones y actualiza el dashboard automáticamente. Los cambios se guardan de forma permanente.</p><h3>Uso básico</h3><ol><li>Configurá la conexión a Pi-Star y presioná <b>Guardar y conectar</b>.</li><li>Volvé al Dashboard para ver TX/RX, últimas estaciones y TG.</li><li>Usá los paneles opcionales sólo si los necesitás; cada uno tiene su propio botón Guardar.</li></ol><div class="help-grid"><article><b>Conexión y datos</b><span>IP, modo TCP/SSH, credenciales y registro de conexión.</span></article><article><b>Dashboard</b><span>Define cuántas últimas estaciones se ven.</span></article><article><b>Identificación</b><span>Activa la base local de contactos y actualiza ENACOM.</span></article><article><b>Alertas</b><span>Elige el sonido al iniciar una transmisión y permite escucharlo antes.</span></article><article><b>Reloj</b><span>Muestra u oculta hora UTC y local en la cabecera.</span></article><article><b>Ponchos</b><span>Configura los mensajes por tiempo de TX y el criterio de ponchero.</span></article><article><b>Ranking</b><span>Activa el ranking de poncheros y la cantidad de posiciones.</span></article><article><b>General</b><span>Define cada cuánto se actualiza la caché de TalkGroups de BrandMeister.</span></article><article><b>A la escucha</b><span>Envía TX cortos fuera del historial principal y fija su tiempo mínimo.</span></article><article><b>Rueda DMR</b><span>Detecta rondas de conversación, orden de turnos y solicitudes de permiso.</span></article><article><b>Registro estaciones</b><span>Guarda las últimas 10 estaciones, completa país y descarga banderas faltantes.</span></article></div><p class="result">Si Pi-Star figura Offline, revisá IP, modo de conexión, usuario/clave SSH y el Registro de conexión.</p></section>`);
    $id('settings-help').onclick = showHelp;
    document.addEventListener('click', event => {
      if (event.target.closest('#help-subpanel, #settings-help')) return;
      if (event.target.closest('#settings button, .tab')) $id('help-subpanel').style.display = 'none';
    });
  }
  setup();
})();
