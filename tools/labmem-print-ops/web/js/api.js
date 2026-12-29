/* HTTP API client with ETag 304 support, timeout retry, and SSE delta stream. */

import {
  state,
  notify,
  pushToast,
  setBootstrap,
  mergeLivePrinters,
} from './store.js';

export const API_BASE = new URL('..', import.meta.url).pathname.replace(/\/+$/, '');

export function apiUrl(path) {
  const clean = String(path || '').startsWith('/') ? path : `/${path}`;
  return `${API_BASE}${clean}`;
}

let bootstrapInFlight = false;
let bootstrapPending = false;
let bootstrapEtag = '';
let bootstrapEtagActor = '';
let sseReconnectTimerId = null;
let sseRetryDelayMs = 2000;

export function closeSse() {
  if (state.sse.source) {
    state.sse.source.close();
    state.sse.source = null;
  }
  if (sseReconnectTimerId) {
    clearTimeout(sseReconnectTimerId);
    sseReconnectTimerId = null;
  }
}

export function showAuthGate(errorMsg = '') {
  state.auth.authenticated = false;
  state.auth.error = errorMsg;
  bootstrapEtag = '';
  closeSse();
  state.sse.status = 'offline';
  state.ui.modal = { type: 'auth_login' };
  notify(['topbar', 'modal']);
}

export async function apiRequest(
  path,
  { method = 'GET', body = undefined, skipAuthGate = false, timeoutMs = 15000, retries = 1 } = {}
) {
  const upper = method.toUpperCase();
  const maxAttempts = upper === 'GET' ? Math.max(1, retries + 1) : 1;
  let lastErr = null;

  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const headers = {};
      if (state.selectedActorId) headers['X-LabMem-Actor'] = state.selectedActorId;
      if (body !== undefined) headers['Content-Type'] = 'application/json; charset=utf-8';
      const res = await fetch(apiUrl(path), {
        method: upper,
        headers,
        credentials: 'same-origin',
        body: body !== undefined ? JSON.stringify(body) : undefined,
        cache: 'no-store',
        signal: controller.signal,
      });
      clearTimeout(timer);

      let parsed = null;
      try {
        parsed = await res.json();
      } catch {
        parsed = null;
      }
      if (res.status === 401 && parsed?.auth_required && !skipAuthGate) {
        state.auth.enabled = true;
        showAuthGate('');
        const err = new Error(parsed?.error || '需要隊內存取口令');
        err.authRequired = true;
        throw err;
      }
      if (!res.ok || (parsed && parsed.ok === false)) {
        throw new Error(parsed?.error || `HTTP ${res.status}`);
      }
      return parsed?.data !== undefined ? parsed.data : parsed;
    } catch (err) {
      clearTimeout(timer);
      if (err?.authRequired) throw err;
      lastErr = err?.name === 'AbortError' ? new Error('連線逾時，請稍後再試') : err;
      const isTransient = err?.name === 'AbortError' || err instanceof TypeError;
      if (attempt + 1 < maxAttempts && isTransient) {
        await new Promise((r) => setTimeout(r, 450));
        continue;
      }
      throw lastErr;
    }
  }
  throw lastErr || new Error('請求失敗');
}

export async function refreshBootstrap({ silent = false, force = false } = {}) {
  if (state.auth.enabled && !state.auth.authenticated) return;
  if (bootstrapInFlight) {
    bootstrapPending = true;
    return;
  }
  bootstrapInFlight = true;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const actor = state.selectedActorId || '';
    const query = actor ? `?actor=${encodeURIComponent(actor)}` : '';
    const headers = {};
    if (actor) headers['X-LabMem-Actor'] = actor;
    if (!force && bootstrapEtag && bootstrapEtagActor === actor) {
      headers['If-None-Match'] = bootstrapEtag;
    }
    const res = await fetch(apiUrl(`/api/bootstrap${query}`), {
      method: 'GET',
      headers,
      credentials: 'same-origin',
      cache: 'no-cache',
      signal: controller.signal,
    });
    clearTimeout(timer);

    if (res.status === 304) {
      return;
    }
    let parsed = null;
    try {
      parsed = await res.json();
    } catch {
      parsed = null;
    }
    if (res.status === 401 && parsed?.auth_required) {
      state.auth.enabled = true;
      showAuthGate('');
      return;
    }
    if (!res.ok || (parsed && parsed.ok === false)) {
      throw new Error(parsed?.error || `HTTP ${res.status}`);
    }
    const etag = res.headers.get('ETag');
    if (etag) {
      bootstrapEtag = etag;
      bootstrapEtagActor = actor;
    }
    state.auth.authenticated = true;
    setBootstrap(parsed?.data ?? parsed);
  } catch (err) {
    clearTimeout(timer);
    if (!silent) {
      const msg = err?.name === 'AbortError' ? '連線逾時' : err?.message || '未知錯誤';
      pushToast(`資料同步失敗：${msg}`, true);
    }
  } finally {
    bootstrapInFlight = false;
    if (bootstrapPending) {
      bootstrapPending = false;
      refreshBootstrap({ silent: true });
    }
  }
}

export function connectSse() {
  closeSse();
  if (state.auth.enabled && !state.auth.authenticated) return;

  state.sse.status = 'connecting';
  notify(['topbar']);

  const es = new EventSource(apiUrl('/api/stream'));
  state.sse.source = es;

  es.addEventListener('hello', () => {
    sseRetryDelayMs = 2000;
    state.sse.status = 'live';
    state.sse.rxCount += 1;
    state.sse.lastUpdatedAt = new Date().toISOString();
    notify(['topbar']);
  });

  es.addEventListener('state_update', (ev) => {
    sseRetryDelayMs = 2000;
    state.sse.status = 'live';
    state.sse.rxCount += 1;
    state.sse.lastUpdatedAt = new Date().toISOString();

    let payload = null;
    try {
      payload = JSON.parse(ev.data || '{}');
    } catch {
      payload = null;
    }
    if (payload && typeof payload.rev === 'number') {
      state.sse.lastRev = payload.rev;
    }
    if (payload && Array.isArray(payload.printers) && payload.printers.length > 0 && state.bootstrap?.printers) {
      const needsRefresh = mergeLivePrinters(payload.printers);
      if (needsRefresh) {
        refreshBootstrap({ silent: true, force: true });
      }
      return;
    }
    notify(['topbar']);
    refreshBootstrap({ silent: true });
  });

  es.onerror = () => {
    closeSse();
    if (state.auth.enabled && !state.auth.authenticated) {
      state.sse.status = 'offline';
      notify(['topbar']);
      return;
    }
    state.sse.status = 'reconnecting';
    notify(['topbar']);
    const delay = sseRetryDelayMs;
    sseRetryDelayMs = Math.min(15000, sseRetryDelayMs * 2);
    sseReconnectTimerId = setTimeout(connectSse, delay);
  };
}
