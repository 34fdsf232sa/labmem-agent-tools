/* Module 02: Queue & Dispatch with persistent search input (never loses focus on SSE). */

import { state } from '../store.js';
import { apiUrl } from '../api.js';
import {
  escapeHtml,
  formatDuration,
  jobPrioritySb,
  jobStatusSb,
  num,
  parseHoldTitle,
  sb,
} from '../format.js';

function ensureQueueShell(host) {
  if (host.querySelector('#queue-list-body')) return;
  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">02</span>
        <span class="panel-title">排程佇列與派發</span>
        <span id="queue-count-sub" class="panel-sub">共 0 盤</span>
      </div>
      <div id="queue-tabs-host" class="panel-tabs"></div>
    </div>
    <div class="queue-toolbar">
      <div class="queue-filter-row">
        <div class="queue-search-wrap">
          <input id="queue-search-input" class="hud-input queue-search-input" type="search" placeholder="搜尋盤名／零件／材料… (/)" autocomplete="off" aria-label="搜尋排程任務">
        </div>
        <div id="queue-vehicle-tabs" class="panel-tabs"></div>
      </div>
      <div id="queue-dispatch-actions" style="display:flex;gap:5px"></div>
    </div>
    <div id="queue-toolbar-note" class="queue-toolbar-note"></div>
    <div id="queue-list-body" class="queue-list"></div>
  `;
}

export function renderModule02() {
  const host = document.getElementById('module-02');
  if (!host) return;
  ensureQueueShell(host);

  const data = state.bootstrap || {};
  const jobs = data.jobs || [];
  const perms = data.permissions || {};
  const tab = state.ui.queueTab;
  const vehFilter = state.ui.vehicleFilter;
  const q = String(state.ui.queueSearch || '').trim().toLowerCase();

  const filtered = jobs.filter((j) => {
    if (tab === 'DONE') {
      if (!(j.status === 'succeeded' || j.status === 'rework_required' || j.status === 'cancelled')) return false;
    } else if (tab === 'P1S' || tab === 'H2S' || tab === 'A1') {
      if (j.printer_id !== tab || !(j.status === 'queued' || j.status === 'printing')) return false;
    } else {
      if (!(j.status === 'queued' || j.status === 'printing')) return false;
    }
    if (vehFilter !== 'ALL' && j.vehicle !== vehFilter) return false;
    if (q) {
      const hay = [j.job_id, j.title, j.part_code, j.plate_name, j.subsystem, j.material_type, j.printer_id]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const countSub = host.querySelector('#queue-count-sub');
  if (countSub) countSub.textContent = `共 ${filtered.length} 盤`;

  const tabsHost = host.querySelector('#queue-tabs-host');
  if (tabsHost) {
    tabsHost.innerHTML = [
      ['ALL', '全部排隊'],
      ['P1S', 'P1S'],
      ['H2S', 'H2S'],
      ['A1', 'A1'],
      ['DONE', '完工/返工'],
    ]
      .map(
        ([id, lbl]) =>
          `<button class="panel-tab ${tab === id ? 'is-active' : ''}" data-action="set-queue-tab" data-tab="${id}">${lbl}</button>`
      )
      .join('');
  }

  const vehHost = host.querySelector('#queue-vehicle-tabs');
  if (vehHost) {
    vehHost.innerHTML = [
      ['ALL', '全部'],
      ['heavy', '重裝'],
      ['sentry', '哨兵'],
    ]
      .map(
        ([id, lbl]) =>
          `<button class="panel-tab ${vehFilter === id ? 'is-active' : ''}" data-action="set-vehicle-filter" data-vehicle="${id}">${lbl}</button>`
      )
      .join('');
  }

  const dispatchHost = host.querySelector('#queue-dispatch-actions');
  if (dispatchHost) {
    dispatchHost.innerHTML = perms.can_manage_dispatch
      ? `<button class="btn btn-xs" data-action="open-import-modal">批次匯入</button>
         <button class="btn btn-xs btn-cobalt" data-action="open-create-job-modal">+ 新建排程</button>`
      : '';
  }

  const noteHost = host.querySelector('#queue-toolbar-note');
  if (noteHost) {
    const keeperNotice =
      !perms.can_manage_dispatch && perms.can_report_plate_swap
        ? sb('換盤員唯讀 · 不可修改派單，可上報列印結果與發工單', 'sb-soft-amber')
        : '';
    noteHost.innerHTML = `
      <span class="mono" style="color:var(--ink3);font-size:10.5px">排序：佇列優先順序 · 同盤禁止重裝與哨兵混排</span>
      ${keeperNotice}
    `;
  }

  const searchInput = host.querySelector('#queue-search-input');
  if (searchInput && document.activeElement !== searchInput && searchInput.value !== state.ui.queueSearch) {
    searchInput.value = state.ui.queueSearch;
  }

  const body = host.querySelector('#queue-list-body');
  if (!body) return;

  if (!filtered.length) {
    body.innerHTML = `<div class="empty-cell">當前篩選下暫無排程任務${
      q || vehFilter !== 'ALL'
        ? '<div style="margin-top:8px"><button class="btn btn-xs" data-action="clear-queue-filters">清除篩選</button></div>'
        : ''
    }</div>`;
    return;
  }

  body.innerHTML = filtered
    .map((j) => {
      const hold = parseHoldTitle(j.title);
      const mismatchChip = j.material_mismatch_warning
        ? sb(`需換料: 機台${j.printer_active_material}→${j.material_type}`, 'sb-soft-amber')
        : '';
      const vehicleChip =
        j.vehicle === 'heavy'
          ? sb('HEAVY 重裝', 'sb-soft-cobalt')
          : j.vehicle === 'sentry'
          ? sb('SENTRY 哨兵', 'sb-magenta')
          : '';
      const reworkChip = j.rework_count > 0 ? sb(`返工×${j.rework_count}`, 'sb-red') : '';
      const rowCls = [
        'job-row',
        j.status === 'printing' ? 'is-printing' : '',
        j.status === 'rework_required' ? 'is-rework' : '',
        hold.isHold ? 'is-hold' : '',
      ]
        .filter(Boolean)
        .join(' ');

      const actions = [];
      if (perms.can_manage_dispatch && j.status === 'queued') {
        actions.push(`<button class="btn btn-xs" data-action="job-move" data-direction="up" data-job-id="${escapeHtml(j.job_id)}" title="上移">▲</button>`);
        actions.push(`<button class="btn btn-xs" data-action="job-move" data-direction="down" data-job-id="${escapeHtml(j.job_id)}" title="下移">▼</button>`);
        actions.push(`<button class="btn btn-xs btn-cobalt" data-action="job-start" data-job-id="${escapeHtml(j.job_id)}">啟動</button>`);
        actions.push(`<button class="btn btn-xs" data-action="open-edit-job-modal" data-job-id="${escapeHtml(j.job_id)}">改派</button>`);
      }
      if (perms.can_report_outcome && (j.status === 'printing' || j.status === 'queued')) {
        actions.push(`<button class="btn btn-xs btn-green" data-action="job-pass" data-job-id="${escapeHtml(j.job_id)}">成功</button>`);
        actions.push(`<button class="btn btn-xs btn-red" data-action="open-rework-modal" data-job-id="${escapeHtml(j.job_id)}">返工</button>`);
      }
      if (j.preview_image_path) {
        actions.push(`<button class="btn btn-xs" data-action="open-preview-modal" data-job-id="${escapeHtml(j.job_id)}">預覽圖</button>`);
      }
      actions.push(`<button class="btn btn-xs" data-action="open-job-detail" data-job-id="${escapeHtml(j.job_id)}">詳情</button>`);

      const thumbHtml = j.preview_image_path
        ? `<button class="job-thumb-btn" data-action="open-preview-modal" data-job-id="${escapeHtml(j.job_id)}" title="查看切片預覽圖">
             <img src="${apiUrl(`/api/jobs/${encodeURIComponent(j.job_id)}/preview`)}" loading="lazy" alt="預覽">
           </button>`
        : '';

      return `
        <div class="${rowCls}" data-job-detail-trigger="${escapeHtml(j.job_id)}">
          ${thumbHtml}
          <div class="job-main">
            <div class="job-row-top">
              <div class="job-title-wrap">
                <span class="mono" style="color:var(--ink3);font-weight:700">#${j.queue_order}</span>
                ${hold.isHold ? sb('暫緩', 'sb-amber') : jobPrioritySb(j.priority)}
                <span class="sb sb-outline">${escapeHtml(j.printer_id)}</span>
                <span class="job-title">${escapeHtml(hold.cleanTitle)}</span>
                ${j.part_code ? `<span class="mono" style="color:var(--ink3);font-size:10.5px">${escapeHtml(j.part_code)}</span>` : ''}
              </div>
              <div style="display:flex;align-items:center;gap:4px;flex-shrink:0">${jobStatusSb(j.status)}</div>
            </div>

            <div class="job-meta-row">
              <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;min-width:0">
                ${vehicleChip}
                ${j.subsystem ? `<span class="sb sb-outline">${escapeHtml(j.subsystem)}</span>` : ''}
                <span class="sb sb-outline">${escapeHtml(j.material_type || '預設')}${j.filament_subtype ? ` · ${escapeHtml(j.filament_subtype)}` : ''}</span>
                ${mismatchChip}
                ${reworkChip}
                <span class="mono">盤 ${j.plate_index}/${j.plate_total} · ${num(j.estimated_grams).toFixed(1)}g / ${formatDuration(j.estimated_min)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap">${actions.join('')}</div>
            </div>
          </div>
        </div>
      `;
    })
    .join('');
}
