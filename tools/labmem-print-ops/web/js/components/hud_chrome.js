/* HUD Chrome: TopBar, 4px Heartbeat Strip, IndexedNavRail, IndexedDock, and Footer. */

import { state, MOBILE_TABS } from '../store.js';
import { escapeHtml, formatTime, hatsuneBrandWordmarkSvg, pixelNumeralSvg, sb } from '../format.js';

export function renderTopBar() {
  const host = document.getElementById('hud-topbar');
  if (!host) return;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const jobs = data.jobs || [];
  const tickets = data.work_orders || [];
  const onlineCount = printers.filter((p) => p.state !== 'OFFLINE').length;
  const printingCount = printers.filter((p) => p.state === 'PRINTING').length;
  const swapCount = printers.filter((p) => p.state === 'WAIT_PLATE_SWAP' || p.plate_status === 'NEEDS_SWAP').length;
  const queuedCount = jobs.filter((j) => j.status === 'queued' || j.status === 'printing').length;
  const openTickets = tickets.filter((w) => w.status !== 'resolved').length;

  const sseChip =
    state.sse.status === 'live'
      ? '<span class="sb sb-green"><span class="sb-dot"></span>即時</span>'
      : state.sse.status === 'reconnecting'
      ? '<span class="sb sb-amber"><span class="sb-dot"></span>同步中</span>'
      : '<span class="sb sb-red"><span class="sb-dot"></span>離線</span>';

  const nextThemeLabel = state.theme === 'void' ? '淺色' : '深黑';
  host.innerHTML = `
    <div class="topbar-desktop-row">
      <div class="hud-brand">
        <div class="brand-cobalt">
          ${hatsuneBrandWordmarkSvg()}
          <div class="brand-sub">HATSUNE HEAVY IND.</div>
        </div>
        <div class="brand-title-wrap">
          <div class="brand-title">3D列印排程與狀態監控</div>
          <div class="brand-meta">P1S / H2S / A1 · 多材料耗材庫 · 實時狀態與工單協同</div>
        </div>
        <div class="topbar-chips">${sseChip}</div>
      </div>

      <div class="hud-kpis">
        <div class="hud-kpi">
          <div class="hud-kpi-label"><span>線上機台</span></div>
          <div class="hud-kpi-val tnum">${onlineCount}/${printers.length || 3}</div>
        </div>
        <div class="hud-kpi">
          <div class="hud-kpi-label"><span>列印中</span></div>
          <div class="hud-kpi-val tnum" style="color:${printingCount ? 'var(--green)' : 'var(--ink)'}">${printingCount}</div>
        </div>
        <div class="hud-kpi">
          <div class="hud-kpi-label"><span>待換盤</span></div>
          <div class="hud-kpi-val tnum" style="color:${swapCount ? 'var(--amber)' : 'var(--ink)'}">${swapCount}</div>
        </div>
        <div class="hud-kpi">
          <div class="hud-kpi-label"><span>排程任務</span></div>
          <div class="hud-kpi-val tnum">${queuedCount}</div>
        </div>
        <div class="hud-kpi">
          <div class="hud-kpi-label"><span>待辦工單</span></div>
          <div class="hud-kpi-val tnum" style="color:${openTickets ? 'var(--amber)' : 'var(--green)'}">${openTickets}</div>
        </div>
      </div>

      <div class="topbar-actions">
        <button class="btn btn-xs" data-action="open-import-modal">匯入</button>
        <button class="btn btn-xs btn-cobalt" data-action="open-feishu-modal">飛書</button>
        <button class="btn btn-xs" data-action="toggle-theme">${nextThemeLabel}</button>
        ${state.auth.enabled && state.auth.authenticated ? '<button class="btn btn-xs" data-action="auth-logout">鎖定</button>' : ''}
        <button class="btn btn-xs btn-fullscreen-opt" data-action="toggle-fullscreen">全螢幕</button>
      </div>
    </div>

    <div class="topbar-mobile-matrix" aria-label="行動端狀態彙總">
      <div class="mobile-kpi-cell">
        <div class="hud-kpi-label"><span>線上機台</span></div>
        <div class="mobile-kpi-val">${onlineCount}/${printers.length || 3} · RX ${state.sse.rxCount}</div>
      </div>
      <div class="mobile-kpi-cell">
        <div class="hud-kpi-label"><span>列印 / 待換盤</span></div>
        <div class="mobile-kpi-val" style="color:${swapCount ? 'var(--amber)' : 'var(--green)'}">印 ${printingCount} / 換 ${swapCount}</div>
      </div>
      <div class="mobile-kpi-cell">
        <div class="hud-kpi-label"><span>排程 / 工單</span></div>
        <div class="mobile-kpi-val" style="color:${openTickets ? 'var(--amber)' : 'var(--ink)'}">Q ${queuedCount} / WO ${openTickets}</div>
      </div>
    </div>
  `;
}

export function updateHeartbeatStrip() {
  const strip = document.getElementById('heartbeat-strip');
  if (!strip) return;
  const phasePx = (state.sse.rxCount * 2) % 8;
  strip.style.setProperty('--rx-phase', `${phasePx}px`);
  strip.classList.toggle('is-live', state.sse.status === 'live');
}

export function renderNavDockAndRail() {
  const activeId = state.ui.activeMobileTab || '01';
  const railHost = document.getElementById('nav-rail');
  const dockHost = document.getElementById('indexed-dock');

  if (railHost) {
    railHost.innerHTML = MOBILE_TABS.map((t) => {
      const isSelected = activeId === t.id;
      return `
        <button class="nav-rail-btn ${isSelected ? 'is-active' : ''}" data-action="select-mobile-tab" data-tab-id="${t.id}">
          ${pixelNumeralSvg(t.id, 3, isSelected ? '#45FE01' : '#6C7483')}
          <span>${escapeHtml(t.label)}</span>
        </button>
      `;
    }).join('');
  }

  if (dockHost) {
    const calSegs = MOBILE_TABS.map((t) => `<div class="cal-seg ${activeId === t.id ? 'is-active' : ''}"></div>`).join('');
    const buttons = MOBILE_TABS.map((t) => {
      const isSelected = activeId === t.id;
      return `
        <button class="dock-tab-btn ${isSelected ? 'is-active' : ''}" data-action="select-mobile-tab" data-tab-id="${t.id}">
          ${pixelNumeralSvg(t.id, 3, isSelected ? '#45FE01' : '#6C7483')}
          <span>${escapeHtml(t.label)}</span>
        </button>
      `;
    }).join('');
    dockHost.innerHTML = `<div class="calibration-ticks">${calSegs}</div><div class="dock-row">${buttons}</div>`;
  }
}

export function renderFooter() {
  const host = document.getElementById('hud-footer');
  if (!host) return;
  const data = state.bootstrap || {};
  const members = data.members || [];
  const actor = data.actor || { display_name: '唯讀訪客', roles: ['viewer'] };
  const perms = data.permissions || {};

  const memberOpts = [
    `<option value="" ${!state.selectedActorId ? 'selected' : ''}>唯讀訪客 (未指定)</option>`,
    ...members.map(
      (m) =>
        `<option value="${escapeHtml(m.feishu_id)}" ${state.selectedActorId === m.feishu_id ? 'selected' : ''}>
          ${escapeHtml(m.display_name)} (${escapeHtml((m.roles || []).join('/'))})
        </option>`
    ),
  ].join('');

  host.innerHTML = `
    <div class="footer-group">
      <span class="mono" style="color:var(--ink3)">身分切換</span>
      <select class="hud-select" style="width:auto;padding:3px 6px" data-action="switch-actor" aria-label="切換操作身分">${memberOpts}</select>
      ${sb(actor.display_name || '唯讀訪客', perms.can_manage_dispatch ? 'sb-green' : perms.can_report_plate_swap ? 'sb-amber' : 'sb-outline')}
    </div>
    <div class="footer-group mono" style="color:var(--ink3)">
      <span>ENDPOINT ${escapeHtml(window.location.origin)}</span>
      <span>· SSE ${state.sse.status.toUpperCase()} rx=${state.sse.rxCount}</span>
      <span>· LAST ${formatTime(data.updated_at)}</span>
    </div>
  `;
}
