const $ = id => document.getElementById(id);
document.documentElement.dataset.platform = window.desktopClient.platform;

let latestSnapshot = null;
let initializedFormKey = '';

function syncModeSelection() {
  const isCustom = $('mode-custom').checked;
  $('mode-auto-card').classList.toggle('selected', !isCustom);
  $('mode-custom-card').classList.toggle('selected', isCustom);
  $('custom-box').classList.toggle('disabled', !isCustom);
}

function renderPresets(presets) {
  const container = $('presets-list');
  container.textContent = '';
  for (const preset of presets ?? []) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'preset-chip';
    btn.textContent = preset.label;
    btn.title = preset.url;
    btn.addEventListener('click', () => {
      $('mode-custom').checked = true;
      $('server-url-input').value = preset.url;
      $('test-feedback').hidden = true;
      syncModeSelection();
      $('server-url-input').focus();
    });
    container.appendChild(btn);
  }
}

function showFeedback(kind, message) {
  const el = $('test-feedback');
  el.hidden = !message;
  el.className = `test-feedback ${kind}`;
  el.textContent = message || '';
}

function render(view) {
  latestSnapshot = view;
  const root = document.documentElement;
  root.lang = view.language;
  root.dataset.theme = view.theme;
  root.dataset.phase = view.phase;

  $('tagline').textContent = view.copy.tagline;
  $('edition').textContent = view.copy.edition;
  $('loading-config-btn').textContent = view.copy.configureServer;
  $('retry-btn').textContent = view.copy.retry;
  $('error-config-btn').textContent = view.copy.configureServer;

  const isStarting = view.phase === 'starting';
  const isError = view.phase === 'error';
  const isConfiguring = view.phase === 'configuring';

  $('loading').hidden = !isStarting;
  $('problem').hidden = !isError;
  $('config-panel').hidden = !isConfiguring;

  if (isStarting) {
    $('step').textContent = view.message || '';
  }

  if (isError) {
    $('problem-title').textContent = view.title || '';
    $('problem-body').textContent = view.message || '';
    $('problem-detail').textContent = view.detail || '';
  }

  if (isConfiguring && view.config) {
    $('config-title').textContent = view.copy.configTitle;
    $('config-subtitle').textContent = view.copy.configSubtitle;
    $('mode-auto-label').textContent = view.copy.modeAuto;
    $('mode-auto-hint').textContent = view.copy.modeAutoHint;
    $('mode-custom-label').textContent = view.copy.modeCustom;
    $('server-url-input').placeholder = view.copy.urlPlaceholder;
    $('presets-label').textContent = view.copy.presetsLabel;
    $('test-btn').textContent = view.copy.testConnection;
    $('save-config-btn').textContent = view.copy.saveAndConnect;
    $('cancel-config-btn').textContent = view.copy.cancel;
    $('cancel-config-btn').hidden = !view.canCancelConfig;

    const formKey = `${view.config.mode}|${view.config.customUrl}|${view.language}`;
    if (formKey !== initializedFormKey) {
      initializedFormKey = formKey;
      $('mode-auto').checked = view.config.mode !== 'custom';
      $('mode-custom').checked = view.config.mode === 'custom';
      $('server-url-input').value = view.config.customUrl || '';
      showFeedback('', '');
      renderPresets(view.presets);
      syncModeSelection();
    }
  } else {
    initializedFormKey = '';
  }
}

$('mode-auto').addEventListener('change', () => {
  showFeedback('', '');
  syncModeSelection();
});
$('mode-custom').addEventListener('change', () => {
  showFeedback('', '');
  syncModeSelection();
  $('server-url-input').focus();
});
$('server-url-input').addEventListener('input', () => {
  if (!$('mode-custom').checked) {
    $('mode-custom').checked = true;
    syncModeSelection();
  }
  showFeedback('', '');
});

$('retry-btn').addEventListener('click', () => window.desktopClient.reconnect());
$('loading-config-btn').addEventListener('click', () => window.desktopClient.openConfig());
$('error-config-btn').addEventListener('click', () => window.desktopClient.openConfig());
$('cancel-config-btn').addEventListener('click', () => window.desktopClient.cancelConfig());

$('test-btn').addEventListener('click', async () => {
  if (!latestSnapshot) return;
  const targetUrl = $('mode-custom').checked
    ? $('server-url-input').value.trim()
    : '';
  $('test-btn').disabled = true;
  $('test-btn').textContent = latestSnapshot.copy.testing;
  showFeedback('', '');
  try {
    const res = await window.desktopClient.testServer({
      mode: $('mode-custom').checked ? 'custom' : 'auto',
      url: targetUrl,
    });
    showFeedback(res.ok ? 'ok' : 'err', res.message);
    if (res.ok && res.normalizedUrl && $('mode-custom').checked) {
      $('server-url-input').value = res.normalizedUrl;
    }
  } finally {
    $('test-btn').disabled = false;
    $('test-btn').textContent = latestSnapshot.copy.testConnection;
  }
});

$('save-config-btn').addEventListener('click', async () => {
  const mode = $('mode-custom').checked ? 'custom' : 'auto';
  const customUrl = $('server-url-input').value.trim();
  const res = await window.desktopClient.saveServerConfig({ mode, customUrl });
  if (res && !res.ok) {
    showFeedback('err', res.message);
  }
});

$('server-url-input').addEventListener('keydown', event => {
  if (event.key === 'Enter') {
    event.preventDefault();
    $('save-config-btn').click();
  }
});

window.desktopClient.onStatus(render);
window.desktopClient.getStatus().then(render);
