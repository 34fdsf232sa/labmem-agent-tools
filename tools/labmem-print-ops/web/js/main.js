/* Entry point for MATRIX // VOID 0px HUD Bento frontend (pure ES2022 modules). */

import {
  state,
  THEME_STORAGE_KEY,
  ACTOR_STORAGE_KEY,
  MOBILE_TABS,
  subscribe,
  notify,
  pushToast,
  dismissToast,
  setActiveMobileTab,
  openModal,
  closeModal,
} from './store.js';
import {
  apiRequest,
  refreshBootstrap,
  connectSse,
  showAuthGate,
} from './api.js';
import {
  renderTopBar,
  updateHeartbeatStrip,
  renderNavDockAndRail,
  renderFooter,
} from './components/hud_chrome.js';
import { renderModule01 } from './components/module_printers.js';
import { renderModule02 } from './components/module_queue.js';
import {
  renderModule03,
  renderModule04,
  renderModule05,
  renderModule07,
} from './components/module_metrics.js';
import { renderModule06, renderModule06ThermalOnly } from './components/module_bottom.js';
import { renderModal, renderToasts } from './components/modals.js';

function applyTheme(nextTheme) {
  state.theme = nextTheme === 'paper' ? 'paper' : 'void';
  document.documentElement.setAttribute('data-theme', state.theme);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, state.theme);
  } catch (_) {}
  notify(['topbar', 'module06_thermal']);
}

function initStateFromLocation() {
  const params = new URLSearchParams(window.location.search);
  const urlActor = params.get('actor');
  let stored = '';
  try {
    stored = localStorage.getItem(ACTOR_STORAGE_KEY) || '';
  } catch (_) {}
  state.selectedActorId = (urlActor || stored || '').trim();

  const tabParam = (params.get('tab') || window.location.hash.replace('#', '') || '01').trim();
  const validTab = MOBILE_TABS.some((t) => t.id === tabParam) ? tabParam : '01';
  setActiveMobileTab(validTab, { pushUrl: false, skipNotify: true });
}

async function switchActor(feishuId) {
  state.selectedActorId = String(feishuId || '').trim();
  try {
    localStorage.setItem(ACTOR_STORAGE_KEY, state.selectedActorId);
  } catch (_) {}
  await refreshBootstrap({ force: true });
  pushToast(`當前身分已切換為：${state.bootstrap?.actor?.display_name || '唯讀訪客'}`);
}

async function handleActionClick(target) {
  const act = target.getAttribute('data-action');
  if (!act) return;

  try {
    switch (act) {
      case 'dismiss-toast':
        dismissToast(Number(target.getAttribute('data-id')));
        break;
      case 'select-mobile-tab':
        setActiveMobileTab(target.getAttribute('data-tab-id') || '01');
        break;
      case 'toggle-theme':
        applyTheme(state.theme === 'void' ? 'paper' : 'void');
        break;
      case 'toggle-fullscreen':
        if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
        else await document.exitFullscreen();
        break;
      case 'set-queue-tab':
        state.ui.queueTab = target.getAttribute('data-tab') || 'ALL';
        notify(['module02']);
        break;
      case 'set-vehicle-filter':
        state.ui.vehicleFilter = target.getAttribute('data-vehicle') || 'ALL';
        notify(['module02']);
        break;
      case 'clear-queue-filters':
        state.ui.queueSearch = '';
        state.ui.vehicleFilter = 'ALL';
        {
          const input = document.getElementById('queue-search-input');
          if (input) input.value = '';
        }
        notify(['module02']);
        break;
      case 'set-kpi-mode':
        state.ui.kpiMode = target.getAttribute('data-mode') || 'PASS_RATE';
        notify(['module03']);
        break;
      case 'set-bottom-tab':
        state.ui.bottomTab = target.getAttribute('data-tab') || 'OVERVIEW';
        notify(['module06']);
        break;
      case 'set-vault-filter':
        state.ui.vaultFilter = target.getAttribute('data-mat') || 'ALL';
        notify(['module07']);
        break;
      case 'close-modal':
        closeModal();
        break;
      case 'auth-logout':
        await apiRequest('/api/auth/logout', { method: 'POST', body: {}, skipAuthGate: true });
        state.bootstrap = null;
        showAuthGate('');
        pushToast('已鎖定控制台');
        break;
      case 'fill-filament-preset': {
        const matInput = document.getElementById('fil-mat');
        if (matInput) matInput.value = target.getAttribute('data-mat') || '';
        break;
      }
      case 'open-filament-modal':
        openModal({ type: 'switch_filament', printerId: target.getAttribute('data-printer-id') });
        break;
      case 'open-create-job-modal':
        openModal({ type: 'create_job' });
        break;
      case 'open-edit-job-modal': {
        const j = (state.bootstrap?.jobs || []).find((x) => x.job_id === target.getAttribute('data-job-id'));
        if (j) openModal({ type: 'edit_job', job: j });
        break;
      }
      case 'open-import-modal':
        openModal({ type: 'import_manifest' });
        break;
      case 'open-rework-modal':
        openModal({ type: 'rework', jobId: target.getAttribute('data-job-id') });
        break;
      case 'open-wo-modal':
        openModal({ type: 'work_order' });
        break;
      case 'open-add-spool-modal':
        openModal({ type: 'spool_add' });
        break;
      case 'open-adjust-spool-modal':
        openModal({ type: 'spool_adjust', spoolId: target.getAttribute('data-spool-id') });
        break;
      case 'open-mount-spool-modal':
        openModal({ type: 'spool_mount', spoolId: target.getAttribute('data-spool-id') });
        break;
      case 'open-member-roles-modal':
        openModal({ type: 'member_roles', feishuId: target.getAttribute('data-feishu-id') });
        break;
      case 'open-add-member-modal':
        openModal({ type: 'member_add' });
        break;
      case 'open-job-detail':
        openModal({ type: 'job_detail', jobId: target.getAttribute('data-job-id') });
        break;
      case 'open-preview-modal':
        openModal({ type: 'preview_image', jobId: target.getAttribute('data-job-id') });
        break;
      case 'open-feishu-modal':
      case 'preview-feishu-fleet': {
        const cardData = await apiRequest('/api/feishu/card?kind=fleet');
        openModal({ type: 'feishu_card', cardPayload: cardData });
        break;
      }
      case 'broadcast-feishu': {
        const dry = target.getAttribute('data-dry') !== 'false';
        const res = await apiRequest('/api/feishu/broadcast', { method: 'POST', body: { kind: 'fleet', dry_run: dry } });
        openModal({ type: 'feishu_card', cardPayload: res });
        pushToast(dry ? '已產生 CardKit 2.0 模擬預覽' : '已推送到飛書工作群');
        break;
      }
      case 'poll-bambu': {
        const res = await apiRequest('/api/telemetry/poll-bambu', { method: 'POST', body: {} });
        pushToast(`Bambu 遙測輪詢完成：更新 ${res.updated_count || 0} 台機台`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'demo-tick':
        await apiRequest('/api/telemetry/demo-tick', { method: 'POST', body: {} });
        await refreshBootstrap({ silent: true, force: true });
        break;
      case 'plate-clear': {
        const pid = target.getAttribute('data-printer-id');
        await apiRequest(`/api/printers/${encodeURIComponent(pid)}/plate`, {
          method: 'POST',
          body: { plate_status: 'CLEAR', note: '看板一鍵確認清檯換盤' },
        });
        pushToast(`${pid} 已確認清檯換盤`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'job-move': {
        const jid = target.getAttribute('data-job-id');
        const dir = target.getAttribute('data-direction');
        await apiRequest(`/api/jobs/${encodeURIComponent(jid)}/move`, { method: 'POST', body: { direction: dir } });
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'job-start': {
        const jid = target.getAttribute('data-job-id');
        await apiRequest(`/api/jobs/${encodeURIComponent(jid)}/status`, { method: 'POST', body: { status: 'printing' } });
        pushToast(`${jid} 已啟動列印`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'job-pass': {
        const jid = target.getAttribute('data-job-id');
        await apiRequest(`/api/jobs/${encodeURIComponent(jid)}/status`, { method: 'POST', body: { status: 'succeeded' } });
        pushToast(`${jid} 已確認列印成功並自動扣料`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'wo-ack': {
        const tid = target.getAttribute('data-ticket-id');
        await apiRequest(`/api/work-orders/${encodeURIComponent(tid)}`, { method: 'PATCH', body: { status: 'acknowledged' } });
        pushToast(`工單 ${tid} 已確認`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      case 'wo-resolve': {
        const tid = target.getAttribute('data-ticket-id');
        await apiRequest(`/api/work-orders/${encodeURIComponent(tid)}`, {
          method: 'PATCH',
          body: { status: 'resolved', resolution_note: '看板標記解決' },
        });
        pushToast(`工單 ${tid} 已解決`);
        await refreshBootstrap({ silent: true, force: true });
        break;
      }
      default:
        break;
    }
  } catch (err) {
    if (!err?.authRequired) pushToast(err.message, true);
  }
}

async function handleActionSubmit(form) {
  const act = form.getAttribute('data-action');
  if (!act) return;
  const fd = new FormData(form);

  try {
    if (act === 'submit-filament') {
      const pid = form.getAttribute('data-printer-id');
      const sid = String(fd.get('spool_id') || '').trim();
      await apiRequest(`/api/printers/${encodeURIComponent(pid)}/filament`, {
        method: 'POST',
        body: {
          material_type: String(fd.get('material_type') || ''),
          filament_subtype: String(fd.get('filament_subtype') || ''),
          color: String(fd.get('color') || ''),
          spool_id: sid || null,
          source: sid ? 'spool' : 'manual',
        },
      });
      closeModal();
      pushToast(`${pid} 當前耗材已切換`);
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-job') {
      const jobId = form.getAttribute('data-job-id');
      const payload = {
        title: String(fd.get('title') || ''),
        printer_id: String(fd.get('printer_id') || ''),
        priority: String(fd.get('priority') || 'normal'),
        material_type: String(fd.get('material_type') || ''),
        filament_subtype: String(fd.get('filament_subtype') || ''),
        vehicle: String(fd.get('vehicle') || ''),
        part_code: String(fd.get('part_code') || ''),
        estimated_grams: Number(fd.get('estimated_grams') || 0),
        estimated_min: Number(fd.get('estimated_min') || 0),
        subsystem: String(fd.get('subsystem') || ''),
        revision: String(fd.get('revision') || ''),
        notes: String(fd.get('notes') || ''),
      };
      if (jobId) {
        await apiRequest(`/api/jobs/${encodeURIComponent(jobId)}`, { method: 'PATCH', body: payload });
        pushToast(`任務 ${jobId} 已更新`);
      } else {
        await apiRequest('/api/jobs', { method: 'POST', body: payload });
        pushToast('已新增到排程佇列');
      }
      closeModal();
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-import') {
      const manifestPath = String(fd.get('manifest_path') || '').trim();
      const batchId = String(fd.get('batch_id') || '').trim();
      const rawText = String(fd.get('raw_text') || '').trim();
      const body = { batch_id: batchId };
      if (manifestPath) body.manifest_path = manifestPath;
      else if (rawText.startsWith('{') || rawText.startsWith('[')) body.manifest = JSON.parse(rawText);
      else if (rawText) body.csv_text = rawText;
      const res = await apiRequest('/api/jobs/import-manifest', { method: 'POST', body });
      closeModal();
      pushToast(`匯入 ${res.imported_count} 條，略過重複 ${res.skipped_duplicates} 條`);
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-rework') {
      const jid = form.getAttribute('data-job-id');
      await apiRequest(`/api/jobs/${encodeURIComponent(jid)}/status`, {
        method: 'POST',
        body: {
          status: 'rework_required',
          rework_reason: String(fd.get('rework_reason') || 'other'),
          actual_grams: Number(fd.get('actual_grams') || 0),
          qa_note: String(fd.get('qa_note') || ''),
          notify_captain_mech_lead: form.querySelector('[name="notify_leads"]')?.checked ?? true,
          create_rework_job: form.querySelector('[name="create_rework_job"]')?.checked ?? false,
        },
      });
      closeModal();
      pushToast(`任務 ${jid} 已標記返工`);
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-work-order') {
      const recipients = fd.getAll('to_member_ids').map((x) => String(x));
      await apiRequest('/api/work-orders', {
        method: 'POST',
        body: {
          title: String(fd.get('title') || ''),
          kind: String(fd.get('kind') || 'general'),
          severity: String(fd.get('severity') || 'warn'),
          printer_id: String(fd.get('printer_id') || '') || null,
          description: String(fd.get('description') || ''),
          to_member_ids: recipients,
        },
      });
      closeModal();
      pushToast('協同工單已發送');
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-spool-add') {
      const mountedPid = String(fd.get('mounted_printer_id') || '').trim();
      await apiRequest('/api/spools', {
        method: 'POST',
        body: {
          material_type: String(fd.get('material_type') || ''),
          filament_subtype: String(fd.get('filament_subtype') || ''),
          brand: String(fd.get('brand') || ''),
          color: String(fd.get('color') || ''),
          color_hex: String(fd.get('color_hex') || '#94a3b8'),
          initial_grams: Number(fd.get('initial_grams') || 1000),
          low_threshold_grams: Number(fd.get('low_threshold_grams') || 200),
          mounted_printer_id: mountedPid || null,
          location: String(fd.get('location') || ''),
        },
      });
      closeModal();
      pushToast('新料盤已入庫');
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-spool-adjust') {
      const sid = form.getAttribute('data-spool-id');
      await apiRequest(`/api/spools/${encodeURIComponent(sid)}/adjust`, {
        method: 'POST',
        body: {
          remaining_grams: Number(fd.get('remaining_grams') || 0),
          reason: String(fd.get('reason') || 'manual_adjust'),
        },
      });
      closeModal();
      pushToast(`料盤 ${sid} 餘量已更新`);
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-spool-mount') {
      const sid = form.getAttribute('data-spool-id');
      const targetPid = String(fd.get('mounted_printer_id') || '').trim();
      await apiRequest(`/api/spools/${encodeURIComponent(sid)}`, {
        method: 'PATCH',
        body: { mounted_printer_id: targetPid || null },
      });
      closeModal();
      pushToast(targetPid ? `料盤 ${sid} 已掛載到 ${targetPid}` : `料盤 ${sid} 已卸載`);
      await refreshBootstrap({ silent: true, force: true });
    } else if (act === 'submit-auth-login') {
      const passcode = String(fd.get('passcode') || '');
      try {
        await apiRequest('/api/auth/login', {
          method: 'POST',
          body: { passcode },
          skipAuthGate: true,
        });
        state.auth.authenticated = true;
        state.auth.error = '';
        state.ui.modal = null;
        notify(['modal']);
        await refreshBootstrap({ silent: true, force: true });
        connectSse();
        pushToast('控制台已解鎖');
      } catch (loginErr) {
        state.auth.error = loginErr.message || '口令錯誤';
        notify(['modal']);
      }
    } else if (act === 'submit-member') {
      const mode = form.getAttribute('data-mode');
      const roles = fd.getAll('roles').map((x) => String(x));
      if (mode === 'member_roles') {
        const fid = form.getAttribute('data-feishu-id');
        await apiRequest(`/api/members/${encodeURIComponent(fid)}/roles`, { method: 'PATCH', body: { roles } });
      } else {
        await apiRequest('/api/members', {
          method: 'POST',
          body: {
            feishu_id: String(fd.get('feishu_id') || ''),
            display_name: String(fd.get('display_name') || ''),
            roles,
            tags: [],
            active: true,
          },
        });
      }
      closeModal();
      pushToast('成員權限已更新');
      await refreshBootstrap({ silent: true, force: true });
    }
  } catch (err) {
    if (!err?.authRequired) pushToast(err.message, true);
  }
}

subscribe(['topbar'], () => {
  renderTopBar();
  updateHeartbeatStrip();
});
subscribe(['heartbeat'], updateHeartbeatStrip);
subscribe(['dock'], renderNavDockAndRail);
subscribe(['module01'], renderModule01);
subscribe(['module02'], renderModule02);
subscribe(['module03'], renderModule03);
subscribe(['module04'], renderModule04);
subscribe(['module05'], renderModule05);
subscribe(['module06'], renderModule06);
subscribe(['module06_thermal'], renderModule06ThermalOnly);
subscribe(['module07'], renderModule07);
subscribe(['footer'], renderFooter);
subscribe(['toasts'], renderToasts);
subscribe(['modal'], renderModal);

document.addEventListener(
  'error',
  (e) => {
    if (e.target && e.target.tagName === 'IMG' && e.target.closest('.job-thumb-btn')) {
      e.target.closest('.job-thumb-btn').style.display = 'none';
    }
  },
  true
);

document.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action]');
  if (btn) {
    handleActionClick(btn);
    return;
  }
  const modalRoot = document.getElementById('modal-root');
  if (modalRoot && e.target === modalRoot) {
    closeModal();
    return;
  }
  const row = e.target.closest('[data-job-detail-trigger]');
  if (row && !e.target.closest('button, a, input, select')) {
    openModal({ type: 'job_detail', jobId: row.getAttribute('data-job-detail-trigger') });
  }
});

document.addEventListener('change', (e) => {
  if (e.target?.getAttribute('data-action') === 'switch-actor') {
    switchActor(e.target.value);
  }
});

document.addEventListener('input', (e) => {
  if (e.target?.id === 'queue-search-input') {
    state.ui.queueSearch = e.target.value || '';
    notify(['module02']);
  }
});

document.addEventListener('submit', (e) => {
  if (e.target?.tagName === 'FORM' && e.target.hasAttribute('data-action')) {
    e.preventDefault();
    handleActionSubmit(e.target);
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && state.ui.modal && state.ui.modal.type !== 'auth_login') {
    closeModal();
    return;
  }
  if (
    e.key === '/' &&
    !state.ui.modal &&
    !e.ctrlKey &&
    !e.metaKey &&
    !e.altKey &&
    !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName || '')
  ) {
    const search = document.getElementById('queue-search-input');
    if (search) {
      e.preventDefault();
      search.focus();
    }
  }
});

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && (!state.auth.enabled || state.auth.authenticated)) {
    refreshBootstrap({ silent: true });
    if (!state.sse.source || state.sse.status !== 'live') {
      connectSse();
    }
  }
});

window.addEventListener('online', () => {
  if (!state.auth.enabled || state.auth.authenticated) {
    refreshBootstrap({ silent: true });
    connectSse();
  }
});

async function bootstrapApp() {
  initStateFromLocation();
  notify(['topbar', 'heartbeat', 'dock', 'module01', 'module02', 'module03', 'module04', 'module05', 'module06', 'module07', 'footer']);
  try {
    const authStatus = await apiRequest('/api/auth/status', { skipAuthGate: true });
    state.auth.enabled = Boolean(authStatus?.enabled);
    state.auth.authenticated = Boolean(authStatus?.authenticated);
    if (state.auth.enabled && !state.auth.authenticated) {
      showAuthGate('');
      return;
    }
  } catch (_) {}
  await refreshBootstrap({ silent: true, force: true });
  connectSse();
}

bootstrapApp();
