import {
  app,
  BrowserWindow,
  Menu,
  Tray,
  WebContentsView,
  dialog,
  ipcMain,
  nativeTheme,
  net,
  screen,
  session,
  shell,
} from 'electron';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { DEFAULT_SERVER_PRESETS } from './defaults.mjs';
import { resolveLanguage, translate } from './i18n.mjs';
import {
  defaultConnectionConfig,
  externalURL,
  loadConnectionConfig,
  normalizeServerURL,
  probeServer,
  resolveActiveServer,
  saveConnectionConfig,
  shouldBypassProxy,
} from './server-config.mjs';

const WINDOWS = process.platform === 'win32';
const MAC = process.platform === 'darwin';
const HEADER_HEIGHT = MAC ? 44 : 0;
const BACKGROUND = { light: '#ffffff', dark: '#141416' };
const PARTITIONS = { direct: 'persist:deeptutor-direct', system: 'persist:deeptutor' };

app.setName('DeepTutor');
if (WINDOWS) app.setAppUserModelId('org.deeptutor.remote-desktop');

const sourceDirectory = path.dirname(fileURLToPath(import.meta.url));
const shellURL = pathToFileURL(path.join(sourceDirectory, 'index.html')).href;
const appIcon = path.join(sourceDirectory, '../assets/icon.ico');
const userRoot =
  process.env.DEEPTUTOR_CLIENT_HOME ||
  path.join(
    WINDOWS ? process.env.LOCALAPPDATA ?? app.getPath('appData') : app.getPath('appData'),
    'DeepTutor Client',
  );
app.setPath('userData', userRoot);

const connectionFile = path.join(userRoot, 'connection.json');
// Optional portable server.json right next to DeepTutor.exe for zero-touch fleet distribution.
const portableSeedFile = app.isPackaged
  ? path.join(path.dirname(process.execPath), 'server.json')
  : path.join(sourceDirectory, '../server.json');

let window;
let tray;
let view;
let connectionConfig = defaultConnectionConfig();
let activeServerUrl = '';
let ui = { language: 'zh', theme: 'light' };
let themePreference = 'system';
let state = { phase: 'starting', message: '', title: '', detail: '' };
let connectController = null;
let serverPrincipal = null;
let desktopPatch = {};
let desktopRequest;
let desktopSyncTimer = null;
let healthPollTimer = null;
let applyingServerBounds = false;
let serverBoundsTimer;
let configWrites = Promise.resolve();
let quitting = false;
let exitAllowed = false;

const t = (key, vars) => translate(ui.language, key, vars);

function agentMarker(version) {
  const osLabel = MAC ? 'macOS' : WINDOWS ? 'Windows' : process.platform;
  return `OpenDeepTutor/${version} (${osLabel}; ${process.arch})`;
}

function partitionFor(origin) {
  return shouldBypassProxy(origin) ? PARTITIONS.direct : PARTITIONS.system;
}

function withinOrigin(target, origin) {
  if (typeof target !== 'string' || !target) return false;
  try {
    return new URL(target, origin).origin === new URL(origin).origin;
  } catch {
    return false;
  }
}

function updateConnectionConfig(update) {
  const result = configWrites.then(async () => {
    connectionConfig = await saveConnectionConfig(connectionFile, update(connectionConfig));
  });
  configWrites = result.catch(() => {});
  return result;
}

function buildPresets() {
  const items = DEFAULT_SERVER_PRESETS.map(p => ({
    url: p.url,
    label: p.label[ui.language] ?? p.label.zh,
  }));
  const known = new Set(items.map(i => i.url));
  for (const recent of connectionConfig.recentUrls ?? []) {
    if (!known.has(recent)) {
      known.add(recent);
      items.push({ url: recent, label: recent });
    }
  }
  return items;
}

function snapshot() {
  return {
    phase: state.phase,
    theme: ui.theme,
    language: ui.language,
    title: state.title || '',
    message: state.message || '',
    detail: state.detail || '',
    activeServerUrl,
    canCancelConfig: Boolean(activeServerUrl && view),
    config: connectionConfig,
    presets: buildPresets(),
    copy: {
      tagline: t('tagline'),
      edition: t('editionLabel', { version: app.getVersion() }),
      retry: t('retry'),
      configureServer: t('configureServer'),
      configTitle: t('configTitle'),
      configSubtitle: t('configSubtitle'),
      modeAuto: t('modeAuto'),
      modeAutoHint: t('modeAutoHint'),
      modeCustom: t('modeCustom'),
      urlPlaceholder: t('urlPlaceholder'),
      presetsLabel: t('presetsLabel'),
      testConnection: t('testConnection'),
      testing: t('testing'),
      saveAndConnect: t('saveAndConnect'),
      cancel: t('cancel'),
    },
  };
}

function publish() {
  if (window && !window.isDestroyed()) {
    window.webContents.send('desktop:status', snapshot());
  }
}

function applyUiThemeAndLanguage(rawUi) {
  if (!rawUi) return;
  const nextLang = resolveLanguage(rawUi.language, ui.language);
  themePreference = rawUi.theme || themePreference;
  const dark =
    themePreference === 'dark' ||
    themePreference === 'glass' ||
    (themePreference === 'system' && nativeTheme.shouldUseDarkColors);
  const nextTheme = dark ? 'dark' : 'light';
  if (nextLang === ui.language && nextTheme === ui.theme) return;
  ui = { language: nextLang, theme: nextTheme };
  window?.setBackgroundColor(BACKGROUND[ui.theme]);
  buildMenu();
  publish();
}

function layoutView() {
  if (!view || !window || window.isDestroyed() || state.phase !== 'ready') return;
  const bounds = window.getContentBounds();
  view.setBounds({
    x: 0,
    y: HEADER_HEIGHT,
    width: bounds.width,
    height: Math.max(1, bounds.height - HEADER_HEIGHT),
  });
}

function detachViewFromWindow() {
  if (!view || !window || window.isDestroyed()) return;
  try {
    window.contentView.removeChildView(view);
  } catch {
    /* already detached */
  }
}

function attachViewToWindow() {
  if (!view || !window || window.isDestroyed()) return;
  window.contentView.addChildView(view);
  layoutView();
}

function destroyContentView() {
  if (!view) return;
  detachViewFromWindow();
  try {
    view.webContents.close();
  } catch {
    /* ignore */
  }
  view = undefined;
}

function trustedShell(event) {
  if (
    event.sender !== window?.webContents ||
    event.senderFrame !== window.webContents.mainFrame ||
    event.senderFrame.url !== shellURL
  ) {
    throw new Error('Untrusted desktop IPC caller');
  }
}

function requestWithConfiguredProxy(url, { timeoutMs, signal, readBody }) {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted();
    const request = net.request({
      url,
      session: session.fromPartition(partitionFor(url)),
      redirect: 'manual',
      useSessionCookies: false,
    });
    const abort = () => finish(new Error('Connection cancelled'));
    const timer = setTimeout(() => finish(new Error('Connection timed out')), timeoutMs);
    let finished = false;
    function finish(error, result) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      if (error) reject(error);
      else resolve(result);
      request.abort();
    }

    signal?.addEventListener('abort', abort, { once: true });
    request.on('error', error => finish(error));
    request.on('redirect', (statusCode, _method, location, rawHeaders) => {
      finish(null, { statusCode, headers: { ...rawHeaders, location }, body: '' });
    });
    request.on('response', response => {
      const headers = {};
      for (const [key, value] of Object.entries(response.headers)) {
        headers[key] = Array.isArray(value) ? value.join(', ') : value;
      }
      const result = { statusCode: response.statusCode, headers, body: '' };
      if (!readBody) {
        finish(null, result);
        return;
      }
      const chunks = [];
      let size = 0;
      response.on('data', chunk => {
        size += chunk.length;
        if (size > 65_536) finish(new Error('UI settings response is too large'));
        else chunks.push(chunk);
      });
      response.on('error', error => finish(error));
      response.on('end', () => finish(null, {
        ...result,
        body: Buffer.concat(chunks).toString('utf8'),
      }));
    });
    request.end();
  });
}

async function requestClientState(origin, patch, principal) {
  const writing = Object.keys(patch).length > 0;
  try {
    const res = await session.fromPartition(partitionFor(origin)).fetch(
      `${origin}/api/settings/client-state`,
      {
        method: writing ? 'PATCH' : 'GET',
        credentials: 'include',
        redirect: 'error',
        cache: 'no-store',
        signal: AbortSignal.timeout(2500),
        headers: writing ? { 'Content-Type': 'application/json' } : undefined,
        body: writing ? JSON.stringify({ principal, desktop: patch }) : undefined,
      },
    );
    if ([401, 403, 404, 409].includes(res.status)) return null;
    if (!res.ok) return undefined;
    const payload = await res.json();
    return payload.version === 1 && typeof payload.principal === 'string' ? payload : null;
  } catch {
    return undefined;
  }
}

let syncedDesktop = {};

async function syncDesktopState() {
  if (!activeServerUrl || !view || view.webContents.isDestroyed() || desktopRequest) return;
  const origin = activeServerUrl;
  const patch = serverPrincipal ? desktopPatch : {};
  const request = requestClientState(origin, patch, serverPrincipal);
  desktopRequest = request;
  const payload = await request;
  if (desktopRequest !== request) return;
  desktopRequest = undefined;
  if (activeServerUrl !== origin || payload === undefined) return;

  const principal = payload?.principal ?? null;
  const accountChanged = serverPrincipal !== principal;
  if (accountChanged) {
    serverPrincipal = principal;
    desktopPatch = {};
  } else {
    for (const [key, value] of Object.entries(patch)) {
      if (desktopPatch[key] === value) delete desktopPatch[key];
    }
  }
  if (!payload) {
    syncedDesktop = {};
    if (accountChanged) view.webContents.setZoomLevel(0);
    return;
  }
  const entries = payload.entries ?? {};
  applyUiThemeAndLanguage({
    language: entries['deeptutor-language'],
    theme: entries['deeptutor-theme'],
  });
  applySyncedDesktopState(payload.desktop ?? {}, accountChanged);
  if (Object.keys(desktopPatch).length > 0 && !quitting) scheduleDesktopStatePush();
}

function scheduleDesktopStatePush() {
  if (desktopSyncTimer) clearTimeout(desktopSyncTimer);
  desktopSyncTimer = setTimeout(() => {
    desktopSyncTimer = null;
    void syncDesktopState();
  }, 500);
}

function rememberWindowBounds() {
  if (applyingServerBounds || !serverPrincipal || quitting || state.phase !== 'ready' ||
      !window || window.isFullScreen() || window.isMinimized()) return;
  const { width, height } = window.getNormalBounds();
  desktopPatch = {
    ...desktopPatch,
    window_bounds: { width: Math.min(7680, width), height: Math.min(4320, height), maximized: window.isMaximized() },
  };
  scheduleDesktopStatePush();
}

function applySyncedDesktopState(desktop, accountChanged) {
  if (!window || window.isDestroyed() || !view || view.webContents.isDestroyed()) return;
  const bounds = desktop.window_bounds;
  const previous = syncedDesktop.window_bounds;
  if (bounds && !desktopPatch.window_bounds && !window.isFullScreen() &&
      (accountChanged || bounds.width !== previous?.width || bounds.height !== previous?.height ||
        bounds.maximized !== previous?.maximized)) {
    const { width, height } = window.getNormalBounds();
    const usable = screen.getDisplayMatching(window.getBounds()).workAreaSize;
    const nextWidth = Math.min(bounds.width ?? width, Math.max(900, usable.width));
    const nextHeight = Math.min(bounds.height ?? height, Math.max(620, usable.height));
    applyingServerBounds = true;
    clearTimeout(serverBoundsTimer);
    if (window.isMaximized() && (bounds.maximized === false || nextWidth !== width || nextHeight !== height)) {
      window.unmaximize();
    }
    if (nextWidth !== width || nextHeight !== height) {
      window.setSize(nextWidth, nextHeight);
      window.center();
    }
    if (bounds.maximized === true && !window.isMaximized()) window.maximize();
    serverBoundsTimer = setTimeout(() => { applyingServerBounds = false; }, 200);
  }
  const zoom = desktop.zoom_level;
  if (desktopPatch.zoom_level === undefined && (accountChanged || zoom !== syncedDesktop.zoom_level)) {
    view.webContents.setZoomLevel(typeof zoom === 'number' && Number.isFinite(zoom) ? zoom : 0);
  }
  syncedDesktop = desktop;
}

async function triggerWebSyncNow() {
  if (view && !view.webContents.isDestroyed()) {
    try {
      await view.webContents.executeJavaScript(
        'window.dispatchEvent(new Event("deeptutor:sync-client-state"));',
      );
    } catch {
      /* The remote page may have just navigated. */
    }
  }
  await syncDesktopState();
}

async function openRemoteView(origin) {
  destroyContentView();
  const partition = partitionFor(origin);
  view = new WebContentsView({
    webPreferences: {
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      partition,
    },
  });
  const content = view.webContents;

  content.setWindowOpenHandler(({ url: target }) => {
    if (withinOrigin(target, origin)) {
      return {
        action: 'allow',
        overrideBrowserWindowOptions: {
          webPreferences: {
            contextIsolation: true,
            sandbox: true,
            nodeIntegration: false,
            webSecurity: true,
            partition,
          },
        },
      };
    }
    if (externalURL(target)) void shell.openExternal(target);
    return { action: 'deny' };
  });

  const restrictNavigation = (event, legacyUrl) => {
    const target = event.url ?? legacyUrl;
    if (withinOrigin(target, origin)) return;
    event.preventDefault();
    if (externalURL(target)) void shell.openExternal(target);
  };

  content.on('will-navigate', restrictNavigation);
  content.on('will-redirect', restrictNavigation);
  content.on('will-attach-webview', event => event.preventDefault());
  content.on('render-process-gone', () => {
    if (content !== view?.webContents) return;
    destroyContentView();
    activeServerUrl = '';
    buildMenu();
    state = { phase: 'error', title: t('errorTitle'), message: t('pageGone'), detail: '' };
    publish();
  });

  await content.loadURL(origin);
}

function startHealthAndUiPoll() {
  if (healthPollTimer) clearInterval(healthPollTimer);
  healthPollTimer = setInterval(async () => {
    if (quitting || state.phase !== 'ready' || !activeServerUrl) return;
    await syncDesktopState();
  }, 15000);
}

async function connectToConfiguredServer() {
  if (quitting) return;
  connectController?.abort();
  const controller = new AbortController();
  connectController = controller;
  void syncDesktopState();

  detachViewFromWindow();
  state = { phase: 'starting', message: '', title: '', detail: '' };
  publish();

  const resolved = await resolveActiveServer(connectionConfig, {
    timeoutMs: 2800,
    signal: controller.signal,
    request: requestWithConfiguredProxy,
    onAttempt: ({ url, index, total }) => {
      if (connectController !== controller) return;
      state = {
        phase: 'starting',
        message: t('connectingTo', { url, index, total }),
        title: '',
        detail: '',
      };
      publish();
    },
  });

  if (connectController !== controller || quitting) return;

  if (!resolved.ok) {
    state = {
      phase: 'error',
      title: t('errorTitle'),
      message: t('errorBody'),
      detail: resolved.error || '',
    };
    publish();
    return;
  }

  state = {
    phase: 'starting',
    message: t('syncingState'),
    title: '',
    detail: '',
  };
  publish();
  activeServerUrl = '';
  serverPrincipal = null;
  desktopPatch = {};
  desktopRequest = undefined;
  syncedDesktop = {};
  try {
    await openRemoteView(resolved.origin);
    if (connectController !== controller || controller.signal.aborted || quitting) return;
    activeServerUrl = resolved.origin;
    state = { phase: 'ready', message: '', title: '', detail: '' };
    if (resolved.ui) applyUiThemeAndLanguage(resolved.ui);
    attachViewToWindow();
    buildMenu();
    publish();
    startHealthAndUiPoll();
    void syncDesktopState();
    void updateConnectionConfig(config => ({
      ...config,
      customUrl: config.mode === 'custom' && resolved.redirectedFromBackendPort ? resolved.origin : config.customUrl,
      lastConnectedUrl: resolved.origin,
      recentUrls: [resolved.origin, ...config.recentUrls.filter(url => url !== resolved.origin)].slice(0, 8),
    })).catch(error => console.warn('Unable to remember the server address:', error.message));
  } catch (error) {
    if (connectController !== controller || controller.signal.aborted || quitting) return;
    destroyContentView();
    buildMenu();
    state = {
      phase: 'error',
      title: t('errorTitle'),
      message: t('errorBody'),
      detail: error?.message || String(error),
    };
    publish();
  }
}

function openConfigScreen() {
  connectController?.abort();
  if (!activeServerUrl) destroyContentView();
  detachViewFromWindow();
  state = { phase: 'configuring', message: '', title: '', detail: '' };
  publish();
}

function cancelConfigScreen() {
  if (activeServerUrl && view && !view.webContents.isDestroyed()) {
    state = { phase: 'ready', message: '', title: '', detail: '' };
    attachViewToWindow();
    publish();
  } else {
    void connectToConfiguredServer();
  }
}

function adjustZoom(delta, reset = false) {
  if (!view || view.webContents.isDestroyed()) return;
  const next = reset ? 0 : Math.max(-3, Math.min(5, view.webContents.getZoomLevel() + delta));
  view.webContents.setZoomLevel(next);
  if (serverPrincipal) {
    desktopPatch = { ...desktopPatch, zoom_level: next };
    scheduleDesktopStatePush();
  }
}

function showMainWindow() {
  if (quitting || !window || window.isDestroyed()) return;
  if (window.isMinimized()) window.restore();
  window.show();
  window.focus();
}

function buildMenu() {
  const statusItem = {
    label: activeServerUrl
      ? t('currentServer', { url: activeServerUrl })
      : t('notConnected'),
    enabled: false,
  };
  const aboutItem = {
    label: t('menuAbout'),
    click: () =>
      dialog.showMessageBox(window, {
        message: `DeepTutor v${app.getVersion()}`,
        detail: t('aboutDetail', {
          version: app.getVersion(),
          server: activeServerUrl || '—',
        }),
      }),
  };

  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      {
        label: t('menuApp'),
        submenu: [
          aboutItem,
          { type: 'separator' },
          { role: 'quit', label: t('menuQuit') },
        ],
      },
      {
        label: t('menuServer'),
        submenu: [
          statusItem,
          { type: 'separator' },
          {
            label: t('menuSwitchServer'),
            accelerator: 'CmdOrCtrl+Shift+S',
            click: () => openConfigScreen(),
          },
          {
            label: t('menuReconnect'),
            accelerator: 'CmdOrCtrl+Shift+R',
            click: () => void connectToConfiguredServer(),
          },
          {
            label: t('menuSyncNow'),
            enabled: Boolean(activeServerUrl),
            click: () => void triggerWebSyncNow(),
          },
          { type: 'separator' },
          {
            label: t('menuOpenBrowser'),
            enabled: Boolean(activeServerUrl),
            click: () => {
              if (activeServerUrl) void shell.openExternal(activeServerUrl);
            },
          },
          {
            label: t('menuOpenConfigDir'),
            click: () => void shell.openPath(userRoot),
          },
        ],
      },
      {
        label: t('menuEdit'),
        submenu: [
          { role: 'undo', label: t('menuUndo') },
          { role: 'redo', label: t('menuRedo') },
          { type: 'separator' },
          { role: 'cut', label: t('menuCut') },
          { role: 'copy', label: t('menuCopy') },
          { role: 'paste', label: t('menuPaste') },
          { role: 'selectAll', label: t('menuSelectAll') },
        ],
      },
      {
        label: t('menuView'),
        submenu: [
          {
            label: t('menuReload'),
            accelerator: 'CmdOrCtrl+R',
            click: () => {
              if (state.phase === 'ready' && view && !view.webContents.isDestroyed()) {
                view.webContents.reload();
              } else {
                void connectToConfiguredServer();
              }
            },
          },
          { type: 'separator' },
          {
            label: t('menuActualSize'),
            accelerator: 'CmdOrCtrl+0',
            click: () => adjustZoom(0, true),
          },
          {
            label: t('menuZoomIn'),
            accelerator: 'CmdOrCtrl+Plus',
            click: () => adjustZoom(0.5),
          },
          {
            label: t('menuZoomOut'),
            accelerator: 'CmdOrCtrl+-',
            click: () => adjustZoom(-0.5),
          },
          { type: 'separator' },
          { role: 'togglefullscreen', label: t('menuFullscreen') },
        ],
      },
      {
        role: 'windowMenu',
        label: t('menuWindow'),
        submenu: [{ role: 'minimize', label: t('menuMinimize') }],
      },
    ]),
  );

  tray?.setContextMenu(Menu.buildFromTemplate([
    { label: t('menuShowWindow'), click: showMainWindow },
    { type: 'separator' },
    { role: 'quit', label: t('menuQuit') },
  ]));
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', showMainWindow);

  app.on('before-quit', event => {
    if (exitAllowed) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    if (healthPollTimer) clearInterval(healthPollTimer);
    if (desktopSyncTimer) clearTimeout(desktopSyncTimer);
    connectController?.abort();

    const finalizeExit = () => {
      if (exitAllowed) return;
      destroyContentView();
      exitAllowed = true;
      app.quit();
    };
    const timeout = setTimeout(finalizeExit, 1800);
    void triggerWebSyncNow().finally(() => {
      clearTimeout(timeout);
      finalizeExit();
    });
  });

  app.on('window-all-closed', () => app.quit());
  app.on('will-quit', () => tray?.destroy());

  app
    .whenReady()
    .then(async () => {
      ui = {
        language: resolveLanguage('', app.getLocale()),
        theme: nativeTheme.shouldUseDarkColors ? 'dark' : 'light',
      };
      connectionConfig = await loadConnectionConfig(connectionFile, portableSeedFile);

      for (const [mode, partition] of Object.entries(PARTITIONS)) {
        const remoteSession = session.fromPartition(partition);
        await remoteSession.setProxy({ mode });
        remoteSession.setUserAgent(`${remoteSession.getUserAgent()} ${agentMarker(app.getVersion())}`);
        remoteSession.setPermissionCheckHandler((contents, permission, requestingOrigin) =>
          permission === 'clipboard-sanitized-write' ||
          (permission === 'media' && contents === view?.webContents &&
            withinOrigin(requestingOrigin, activeServerUrl)),
        );
        remoteSession.setPermissionRequestHandler(async (contents, permission, callback, details) => {
          if (permission === 'clipboard-sanitized-write') return callback(true);
          if (permission !== 'media' || contents !== view?.webContents ||
              !withinOrigin(details.requestingUrl, activeServerUrl)) return callback(false);
          const result = await dialog.showMessageBox(window, {
            type: 'question',
            message: t('mediaPrompt'),
            buttons: [t('deny'), t('allow')],
            defaultId: 0,
            cancelId: 0,
          });
          callback(result.response === 1 && contents === view?.webContents);
        });
      }
      nativeTheme.on('updated', () => applyUiThemeAndLanguage({}));

      window = new BrowserWindow({
        title: 'DeepTutor',
        width: 1380,
        height: 920,
        minWidth: 900,
        minHeight: 620,
        icon: appIcon,
        backgroundColor: BACKGROUND[ui.theme],
        ...(MAC ? { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 18, y: 16 } } : {}),
        webPreferences: {
          preload: path.join(sourceDirectory, 'preload.cjs'),
          contextIsolation: true,
          sandbox: true,
          nodeIntegration: false,
        },
      });

      if (WINDOWS) {
        tray = new Tray(appIcon);
        tray.setToolTip(app.getName());
        tray.on('click', showMainWindow);
        window.on('minimize', () => window.hide());
      }

      window.webContents.on('will-navigate', event => event.preventDefault());
      window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      window.on('resize', () => {
        layoutView();
        rememberWindowBounds();
      });
      window.on('maximize', rememberWindowBounds);
      window.on('unmaximize', rememberWindowBounds);
      window.on('focus', () => {
        if (state.phase === 'ready') void syncDesktopState();
      });
      window.on('close', event => {
        if (!exitAllowed) {
          event.preventDefault();
          app.quit();
        }
      });

      const handlers = {
        status: () => snapshot(),
        reconnect: () => {
          void connectToConfiguredServer();
        },
        'open-config': () => {
          openConfigScreen();
        },
        'cancel-config': () => {
          cancelConfigScreen();
        },
        'test-server': async payload => {
          try {
            if (payload?.mode === 'auto') {
              const res = await resolveActiveServer(
                { ...connectionConfig, mode: 'auto' },
                { timeoutMs: 3200, request: requestWithConfiguredProxy },
              );
              if (res.ok) {
                return {
                  ok: true,
                  normalizedUrl: res.origin,
                  message: t('testOk', { ms: res.latencyMs, origin: res.origin }),
                };
              }
              return { ok: false, message: t('testFail', { error: res.error }) };
            }
            const normalized = normalizeServerURL(payload?.url ?? '');
            const res = await probeServer(normalized, { timeoutMs: 3500, request: requestWithConfiguredProxy });
            if (res.ok) {
              return {
                ok: true,
                normalizedUrl: res.origin,
                message: t('testOk', { ms: res.latencyMs, origin: res.origin }),
              };
            }
            return { ok: false, message: t('testFail', { error: res.error }) };
          } catch (error) {
            return {
              ok: false,
              message: t('testFail', { error: error?.message || String(error) }),
            };
          }
        },
        'save-config': async payload => {
          try {
            const mode = payload?.mode === 'custom' ? 'custom' : 'auto';
            let customUrl = connectionConfig.customUrl;
            if (mode === 'custom') {
              customUrl = normalizeServerURL(payload?.customUrl ?? '');
            } else if (payload?.customUrl?.trim()) {
              try {
                customUrl = normalizeServerURL(payload.customUrl);
              } catch {
                /* keep existing */
              }
            }
            await updateConnectionConfig(config => ({
              ...config,
              mode,
              customUrl,
            }));
            void connectToConfiguredServer();
            return { ok: true };
          } catch (error) {
            return {
              ok: false,
              message: t('testFail', { error: error?.message || String(error) }),
            };
          }
        },
      };

      for (const [channel, handler] of Object.entries(handlers)) {
        ipcMain.handle(`desktop:${channel}`, (event, ...args) => {
          trustedShell(event);
          return handler(...args);
        });
      }

      buildMenu();
      await window.loadURL(shellURL);
      void connectToConfiguredServer();
    })
    .catch(error => {
      dialog.showErrorBox('DeepTutor', error?.message || String(error));
      exitAllowed = true;
      app.quit();
    });
}
