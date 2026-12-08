import {
  CHAT_RESPONSE_TIMEOUT_STORAGE_KEY,
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_THEME_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  LANGUAGE_STORAGE_KEY,
  RESPONSE_LANGUAGE_EVENT,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  resolveResponseLanguage,
} from "@/context/app-shell-storage";
import { fetchAuthStatus } from "@/lib/auth";
import {
  type LearningDisplay,
  publishLearningDisplay,
} from "@/lib/learning-display";
import { recoveryPrincipal } from "@/lib/recovery-principal";
import {
  COLLAPSED_GROUPS_STORAGE_KEY,
  NAV_LAYOUT_STORAGE_KEY,
  SESSION_ORDER_STORAGE_KEY,
} from "@/lib/sidebar-layout";
import { THEME_STORAGE_KEY } from "@/lib/theme";
import {
  UI_LAYOUT_EVENT,
  UI_LAYOUT_STORAGE_KEY,
  applyUiLayoutToDocument,
  readStoredUiLayout,
} from "@/lib/ui-layout";
import { apiFetch, apiUrl } from "@/shared/api/client";
import {
  browserStorage,
  createBrowserStorageStore,
  subscribeToLocalStorageWrites,
} from "@/shared/storage";

// The server validates the same set before saving any browser key.
const syncableKeys = new Set([
  NAV_LAYOUT_STORAGE_KEY,
  SESSION_ORDER_STORAGE_KEY,
  COLLAPSED_GROUPS_STORAGE_KEY,
  "deeptutor.sidebar.moreExpanded",
  "deeptutor.sidebarCollapsed",
  "deeptutor.navigation.learning.open",
  "deeptutor.navigation.learning.sort",
  "deeptutor.navigation.chats.sort",
  "deeptutor.navigation.partners.sort",
  UI_LAYOUT_STORAGE_KEY,
  "deeptutor:workspace",
  "deeptutor.co_writer.split_ratio.v2",
  "deeptutor.co_writer.sync_scroll.v2",
  "dt.reader.textPreferences",
  "dt.reader.pdfZoom",
  "dt.reader.autoJump",
]);

const projectedKeys = [
  THEME_STORAGE_KEY,
  LANGUAGE_STORAGE_KEY,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  CODE_BLOCK_THEME_STORAGE_KEY,
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  CHAT_RESPONSE_TIMEOUT_STORAGE_KEY,
];
const syncedKeys = [...syncableKeys, ...projectedKeys];
const CACHE_OWNER_KEY = "deeptutor.clientStateOwner";
const IMPORTED_KEY = "deeptutor.clientStateImported";
const DEBOUNCE_MS = 250;
const POLL_INTERVAL_MS = 15_000;
const MAX_VALUE_LENGTH = 65_536;

interface ClientState {
  version: number;
  principal: string;
  entries: Record<string, string>;
  display: LearningDisplay;
}

function applyStorageChanges(changes: Map<string, string | null>): void {
  // Remote changes update localStorage without going through the write observer.
  const storage = createBrowserStorageStore();
  const notifications: StorageEvent[] = [];
  for (const [key, newValue] of changes) {
    const oldValue = storage.readRaw("local", key);
    if (oldValue === newValue) continue;
    const saved = newValue === null
      ? storage.removeRaw("local", key)
      : storage.writeRaw("local", key, newValue);
    if (saved) {
      notifications.push(new StorageEvent("storage", {
        key, newValue, oldValue, storageArea: window.localStorage,
      }));
    }
  }
  for (const event of notifications) window.dispatchEvent(event);
  if (notifications.some(({ key }) => key === UI_LAYOUT_STORAGE_KEY)) {
    const layout = readStoredUiLayout();
    applyUiLayoutToDocument(layout);
    window.dispatchEvent(new CustomEvent(UI_LAYOUT_EVENT, { detail: { layout } }));
  }
  if (notifications.some(({ key }) =>
    key === LANGUAGE_STORAGE_KEY || key === RESPONSE_LANGUAGE_STORAGE_KEY
  )) {
    window.dispatchEvent(new CustomEvent(RESPONSE_LANGUAGE_EVENT, {
      detail: { language: resolveResponseLanguage(
        storage.readRaw("local", RESPONSE_LANGUAGE_STORAGE_KEY),
        storage.readRaw("local", LANGUAGE_STORAGE_KEY),
      ) },
    }));
  }
}

export function prepareClientStateCache(principal: string | null): void {
  const cached = browserStorage.readRaw("local", CACHE_OWNER_KEY);
  if (cached === principal) return;
  if (cached !== null || principal !== "single-user") {
    applyStorageChanges(new Map(syncedKeys.map((key) => [key, null])));
  }
  if (principal !== null) {
    browserStorage.writeRaw("local", CACHE_OWNER_KEY, principal);
  } else {
    browserStorage.removeRaw("local", CACHE_OWNER_KEY);
  }
}

export function startClientStateSync(principal: string): () => void {
  const lifetime = new AbortController();
  const pending = new Map<string, string | null>();
  let serverEntries = new Map<string, string>();
  let display: LearningDisplay | undefined;
  let initialized = false;
  let inFlight = false;
  let timer: ReturnType<typeof setTimeout> | undefined;

  const isCurrent = () => !lifetime.signal.aborted && recoveryPrincipal() === principal;

  function scheduleSync(): void {
    clearTimeout(timer);
    timer = setTimeout(() => void sync(), DEBOUNCE_MS);
  }

  function apply(state: ClientState): void {
    const importLocal = !initialized && principal === "single-user" &&
      browserStorage.readRaw("local", IMPORTED_KEY) !== "1";
    const changes = new Map<string, string | null>();
    const nextEntries = new Map<string, string>();
    for (const key of syncedKeys) {
      const value = state.entries[key];
      if (typeof value === "string" && value.length <= MAX_VALUE_LENGTH) {
        nextEntries.set(key, value);
        if (!pending.has(key) && value !== serverEntries.get(key)) changes.set(key, value);
      } else if (syncableKeys.has(key) && !initialized && importLocal) {
        const local = browserStorage.readRaw("local", key);
        if (local !== null && local.length <= MAX_VALUE_LENGTH && !pending.has(key)) {
          pending.set(key, local);
        }
      } else if (!pending.has(key) && (serverEntries.has(key) ||
        (!initialized && syncableKeys.has(key)))) {
        changes.set(key, null);
      }
    }
    serverEntries = nextEntries;
    initialized = true;
    applyStorageChanges(changes);
    if (state.display && (display?.content_font_scale !== state.display.content_font_scale ||
      display.content_line_spacing !== state.display.content_line_spacing)) {
      display = state.display;
      publishLearningDisplay(display, principal);
    }
  }

  async function sync(keepalive = false): Promise<void> {
    if (!isCurrent() || inFlight || (keepalive && (!initialized || !pending.size))) return;
    const patch = initialized ? new Map(pending) : new Map<string, string | null>();
    const body = patch.size
      ? JSON.stringify({ principal, entries: Object.fromEntries(patch) })
      : undefined;
    if (keepalive && body && new TextEncoder().encode(body).length > 60_000) return;
    inFlight = true;
    let retryAfterSuccess = false;
    try {
      const response = await apiFetch(apiUrl("/api/settings/client-state"), {
        method: body ? "PATCH" : "GET",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body,
        cache: "no-store",
        keepalive,
        signal: lifetime.signal,
        skipAuthRedirect: true,
      });
      if (!isCurrent()) return;
      if (response.status === 401 || response.status === 409) void fetchAuthStatus();
      if (!response.ok) return;
      const state = (await response.json()) as ClientState;
      if (!isCurrent() || state.version !== 1 || !state.entries) return;
      if (state.principal !== principal) {
        void fetchAuthStatus();
        return;
      }
      for (const [key, value] of patch) {
        if (pending.get(key) === value) pending.delete(key);
      }
      apply(state);
      if (principal === "single-user" && pending.size === 0) {
        browserStorage.writeRaw("local", IMPORTED_KEY, "1");
      }
      retryAfterSuccess = pending.size > 0;
    } catch {
      // A temporarily unavailable server can be retried on the next poll or focus.
    } finally {
      inFlight = false;
      if (retryAfterSuccess && isCurrent()) scheduleSync();
    }
  }

  const unsubscribe = subscribeToLocalStorageWrites((key, value) => {
    if (!isCurrent() || !syncableKeys.has(key) || (value !== null && value.length > MAX_VALUE_LENGTH)) return;
    pending.set(key, value);
    scheduleSync();
  });
  const refresh = () => void sync();
  const flushOnHide = () => void sync(true);
  const onVisibility = () => {
    if (document.visibilityState === "visible") refresh();
    else flushOnHide();
  };
  window.addEventListener("focus", refresh);
  window.addEventListener("pagehide", flushOnHide);
  window.addEventListener("deeptutor:sync-client-state", refresh);
  document.addEventListener("visibilitychange", onVisibility);
  const poll = setInterval(() => {
    if (document.visibilityState === "visible") refresh();
  }, POLL_INTERVAL_MS);
  refresh();

  return () => {
    lifetime.abort();
    unsubscribe();
    clearTimeout(timer);
    clearInterval(poll);
    window.removeEventListener("focus", refresh);
    window.removeEventListener("pagehide", flushOnHide);
    window.removeEventListener("deeptutor:sync-client-state", refresh);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
