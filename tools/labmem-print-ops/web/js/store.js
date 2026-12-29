/* Shared constants and slice-based pub/sub store for MATRIX // VOID HUD. */

export const THEME_STORAGE_KEY = 'labmem_print_ops_theme';
export const ACTOR_STORAGE_KEY = 'labmem_print_ops_actor';

export const MOBILE_TABS = [
  { id: '01', label: '機台', en: 'PRINTER' },
  { id: '02', label: '排程', en: 'QUEUE' },
  { id: '03', label: '耗材', en: 'SPOOLS' },
  { id: '04', label: '工單', en: 'TICKET' },
  { id: '05', label: '監控', en: 'MONITOR' },
];

export const ROLE_META = {
  admin: { label: '管理員', code: 'ADMIN', cls: 'sb-cobalt' },
  captain: { label: '隊長', code: 'CAPTAIN', cls: 'sb-cobalt' },
  mech_lead: { label: '機械組長', code: 'MECH_LEAD', cls: 'sb-green' },
  mech: { label: '機械組成員', code: 'MECH', cls: 'sb-soft-green' },
  keeper: { label: '換盤員 / 守護者', code: 'KEEPER', cls: 'sb-amber' },
  viewer: { label: '唯讀訪客', code: 'VIEWER', cls: 'sb-outline' },
};

export const ALL_ROLES = ['admin', 'captain', 'mech_lead', 'mech', 'keeper', 'viewer'];

export const REWORK_REASONS = [
  { value: 'warping', label: '翹邊 warping' },
  { value: 'bed_adhesion', label: '首層脫底 bed_adhesion' },
  { value: 'layer_shift', label: '錯層 layer_shift' },
  { value: 'stringing_clog', label: '拉絲／堵頭 stringing_clog' },
  { value: 'dimensional_fit', label: '尺寸裝配偏差 dimensional_fit' },
  { value: 'material_mismatch', label: '耗材不符 material_mismatch' },
  { value: 'support_damage', label: '支撐損傷 support_damage' },
  { value: 'design_revision', label: '結構改版 design_revision' },
  { value: 'other', label: '其他 other' },
];

export const WORK_ORDER_KINDS = [
  { value: 'plate_swap', label: '換盤確認 (plate_swap)' },
  { value: 'printer_fault', label: '裝置故障／炒麵 (printer_fault)' },
  { value: 'rework_notice', label: '返工通知 (rework_notice)' },
  { value: 'filament_low', label: '耗材不足 (filament_low)' },
  { value: 'dispatch_request', label: '派單請求 (dispatch_request)' },
  { value: 'general', label: '通用協同 (general)' },
];

export const PRINTER_ACCENTS = {
  P1S: '#00E676',
  H2S: '#FFB300',
  A1: '#637BFF',
};

export function printerColor(printerId, theme = state.theme) {
  if (theme === 'paper') {
    const light = { P1S: '#009B4D', H2S: '#B87200', A1: '#3949D8' };
    return light[printerId] || '#39404A';
  }
  return PRINTER_ACCENTS[printerId] || '#00E676';
}

export const state = {
  theme: document.documentElement.getAttribute('data-theme') || 'void',
  selectedActorId: '',
  bootstrap: null,
  auth: { enabled: false, authenticated: true, error: '' },
  sse: { status: 'connecting', rxCount: 0, lastUpdatedAt: null, lastRev: 0, source: null },
  toasts: [],
  ui: {
    activeMobileTab: '01',
    queueTab: 'ALL',
    queueSearch: '',
    vehicleFilter: 'ALL',
    kpiMode: 'PASS_RATE',
    bottomTab: 'OVERVIEW',
    vaultFilter: 'ALL',
    modal: null,
  },
};

const listeners = new Set();

export function subscribe(slices, handler) {
  const entry = { slices: new Set(slices), handler };
  listeners.add(entry);
  return () => listeners.delete(entry);
}

export function notify(slices) {
  const changed = Array.isArray(slices) ? slices : [slices];
  for (const entry of listeners) {
    if (changed.some((s) => entry.slices.has(s) || entry.slices.has('*'))) {
      entry.handler(changed);
    }
  }
}

export function pushToast(message, isError = false) {
  const id = Date.now() + Math.random();
  state.toasts.push({ id, message, isError });
  if (state.toasts.length > 4) state.toasts.shift();
  notify(['toasts']);
  setTimeout(() => dismissToast(id), 4500);
}

export function dismissToast(id) {
  const before = state.toasts.length;
  state.toasts = state.toasts.filter((t) => t.id !== id);
  if (state.toasts.length !== before) notify(['toasts']);
}

export function setBootstrap(data) {
  state.bootstrap = data;
  if (data && typeof data.state_rev === 'number') {
    state.sse.lastRev = Math.max(state.sse.lastRev, data.state_rev);
  }
  notify(['topbar', 'heartbeat', 'dock', 'module01', 'module02', 'module03', 'module04', 'module05', 'module06', 'module07', 'footer']);
}

/**
 * Merge live printer deltas from SSE directly into bootstrap state without
 * touching module02 (queue DOM / search focus) or triggering HTTP polling.
 */
export function mergeLivePrinters(incoming) {
  if (!Array.isArray(incoming) || !incoming.length || !state.bootstrap?.printers) {
    return true;
  }
  let needsFullRefresh = false;
  let updatedAny = false;
  const byId = new Map(state.bootstrap.printers.map((p) => [p.printer_id, p]));
  for (const patch of incoming) {
    if (!patch || !patch.printer_id) continue;
    const current = byId.get(patch.printer_id);
    if (!current) {
      needsFullRefresh = true;
      continue;
    }
    if (patch.active_job_id !== undefined && patch.active_job_id !== current.active_job_id) {
      needsFullRefresh = true;
    }
    Object.assign(current, patch);
    updatedAny = true;
    if (patch.updated_at && (!state.bootstrap.updated_at || patch.updated_at > state.bootstrap.updated_at)) {
      state.bootstrap.updated_at = patch.updated_at;
    }
  }
  if (updatedAny) {
    notify(['topbar', 'heartbeat', 'module01', 'module03', 'module05', 'module06_thermal', 'footer']);
  }
  return needsFullRefresh;
}

export function setActiveMobileTab(tabId, { pushUrl = true, skipNotify = false } = {}) {
  const clean = MOBILE_TABS.some((t) => t.id === tabId) ? tabId : '01';
  state.ui.activeMobileTab = clean;
  if (clean === '04') state.ui.bottomTab = 'TICKETS';
  else if (clean === '05') state.ui.bottomTab = 'OVERVIEW';

  const ws = document.getElementById('hud-workspace');
  if (ws) ws.setAttribute('data-active-tab', clean);

  if (pushUrl) {
    try {
      const url = new URL(window.location.href);
      url.searchParams.set('tab', clean);
      window.history.replaceState({}, '', url.toString());
    } catch (_) {}
  }

  if (!skipNotify) {
    notify(['dock', 'module06']);
  }
}

export function openModal(modalState) {
  state.ui.modal = modalState;
  notify(['modal']);
}

export function closeModal() {
  if (state.auth.enabled && !state.auth.authenticated && state.ui.modal?.type === 'auth_login') {
    return;
  }
  state.ui.modal = null;
  notify(['modal']);
}
