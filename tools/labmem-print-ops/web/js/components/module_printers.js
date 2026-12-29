/* Module 01: Printer Live Status cards (MATRIX // VOID HUD with clean telemetry). */

import { state } from '../store.js';
import {
  clamp,
  dedupeSubtype,
  escapeHtml,
  num,
  parseHoldTitle,
  parsePlateDisplay,
  plateStatusSb,
  printerStateSb,
  sb,
  shouldShowChamber,
} from '../format.js';

export function renderModule01() {
  const host = document.getElementById('module-01');
  if (!host) return;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const jobs = data.jobs || [];
  const perms = data.permissions || {};

  const cards = printers
    .map((p) => {
      const tel = p.telemetry || {};
      const rawPct = tel.progress_pct ?? tel.mc_percent;
      const hasPct = rawPct !== null && rawPct !== undefined && Number.isFinite(Number(rawPct));
      const pct = hasPct ? clamp(Math.round(Number(rawPct)), 0, 100) : 0;
      const showPct = p.state === 'PRINTING' || p.state === 'WAIT_PLATE_SWAP' || p.state === 'PAUSED' || (hasPct && pct > 0);
      const layer = tel.layer_num ?? 0;
      const totalLayer = tel.total_layer_num ?? 0;
      const noz = tel.nozzle_temp ?? tel.nozzle_temper;
      const nozT = tel.nozzle_target ?? tel.nozzle_target_temper;
      const bed = tel.bed_temp ?? tel.bed_temper;
      const bedT = tel.bed_target ?? tel.bed_target_temper;
      const chm = tel.chamber_temp ?? tel.chamber_temper;
      const rem = tel.remaining_min;

      const activeMat = p.active_material || '未設定';
      const activeSub = dedupeSubtype(activeMat, p.active_filament_subtype || p.filament_subtype);
      const matSource =
        p.active_filament_source === 'bambu_studio'
          ? sb('BAMBU 同步', 'sb-soft-green')
          : p.active_filament_source === 'spool'
          ? sb('料盤掛載', 'sb-soft-cobalt')
          : sb('手動設定', 'sb-outline');

      const trays = Array.isArray(p.ams_trays) ? p.ams_trays : [];
      const showTrays = trays.length > 1 || trays.some((tr) => tr.remain_pct != null);
      const trayPills = showTrays
        ? `<div class="ams-tray-row">${trays
            .slice(0, 5)
            .map((tr) => {
              const tSub = dedupeSubtype(tr.tray_type, tr.tray_sub_brands);
              const remTxt = tr.remain_pct != null && Number.isFinite(Number(tr.remain_pct)) ? ` ${tr.remain_pct}%` : '';
              return `<span class="ams-tray-pill ${tr.is_active ? 'is-active' : ''}">
                <span class="color-swatch" style="width:7px;height:7px;background:${escapeHtml(tr.color_hex || '#94a3b8')}"></span>
                ${escapeHtml(tr.slot || 'TRAY')} ${escapeHtml(tr.tray_type || '')}${tSub ? ` ${escapeHtml(tSub)}` : ''}${remTxt}
              </span>`;
            })
            .join('')}</div>`
        : '';

      const activeJob = p.active_job;
      const plateDisp = parsePlateDisplay(tel.subtask_name || activeJob?.plate_name || activeJob?.title);
      const jobText = activeJob
        ? `當前任務：${activeJob.job_id} · ${plateDisp.display || activeJob.title}`
        : plateDisp.display
        ? `Bambu 檔案：${plateDisp.display}`
        : '當前空閒 · 可隨時派單啟動';

      const nextQueuedJob = jobs.find(
        (j) =>
          j.printer_id === p.printer_id &&
          j.status === 'queued' &&
          !parseHoldTitle(j.title).isHold
      );

      const canOutcome = Boolean(perms.can_report_outcome && activeJob);
      const pctCls = p.state === 'WAIT_PLATE_SWAP' ? 'is-swap' : !showPct ? 'is-idle' : '';
      const barCls = p.state === 'WAIT_PLATE_SWAP' ? 'is-swap' : p.state === 'FAILED' ? 'is-failed' : '';

      return `
        <article class="printer-card">
          <div class="printer-card-top">
            <div class="printer-id-wrap">
              <span class="printer-id-tag">${escapeHtml(p.printer_id)}</span>
              <div style="min-width:0">
                <div style="font-weight:700;font-size:12px">${escapeHtml(p.name)}</div>
                <div class="printer-spec">${escapeHtml(p.build_volume_mm || '')} · 噴嘴 ${num(p.nozzle_mm, 0.4)}mm</div>
              </div>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
              ${printerStateSb(p.state)}
              <span class="printer-pct tnum ${pctCls}">${showPct ? `${pct}%` : '--'}</span>
            </div>
          </div>

          <div class="printer-progress-track">
            <div class="printer-progress-fill ${barCls}" style="width:${showPct ? pct : 0}%"></div>
          </div>

          <div class="telemetry-mini-grid">
            <div class="tel-cell">
              <span class="tel-cell-lbl">噴嘴</span>
              <span class="tel-cell-val tnum">${noz != null ? `${Number(noz).toFixed(1)}/${nozT ?? '-'}°C` : '--'}</span>
            </div>
            <div class="tel-cell">
              <span class="tel-cell-lbl">熱床</span>
              <span class="tel-cell-val tnum">${bed != null ? `${Number(bed).toFixed(1)}/${bedT ?? '-'}°C` : '--'}</span>
            </div>
            <div class="tel-cell">
              <span class="tel-cell-lbl">層數</span>
              <span class="tel-cell-val tnum">${totalLayer ? `${layer}/${totalLayer}` : '--'}</span>
            </div>
            <div class="tel-cell">
              <span class="tel-cell-lbl">${shouldShowChamber(chm) ? '剩餘 / 腔溫' : '剩餘'}</span>
              <span class="tel-cell-val tnum">${rem != null ? `${rem}m` : '--'}${shouldShowChamber(chm) ? ` · ${Number(chm).toFixed(0)}°C` : ''}</span>
            </div>
          </div>

          <div class="filament-strip">
            <div class="filament-info">
              <span class="color-swatch" style="background:${escapeHtml(p.active_color_hex || '#94a3b8')}"></span>
              <span class="mono" style="font-weight:700">${escapeHtml(activeMat)}</span>
              ${activeSub ? `<span style="color:var(--ink2);font-size:11px">${escapeHtml(activeSub)}</span>` : ''}
              ${matSource}
            </div>
            ${
              perms.can_manage_dispatch || perms.can_manage_consumables
                ? `<button class="btn btn-xs" data-action="open-filament-modal" data-printer-id="${escapeHtml(p.printer_id)}">切換耗材</button>`
                : sb('非機台管理員', 'sb-outline')
            }
          </div>

          ${trayPills}

          <div class="printer-actions-row">
            <div class="printer-job-line" title="${escapeHtml(plateDisp.full || jobText)}">${escapeHtml(jobText)}</div>
            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap">
              ${plateStatusSb(p.plate_status)}
              ${
                perms.can_report_plate_swap && (p.plate_status === 'NEEDS_SWAP' || p.state === 'WAIT_PLATE_SWAP')
                  ? `<button class="btn btn-xs btn-amber" data-action="plate-clear" data-printer-id="${escapeHtml(p.printer_id)}">確認換盤清檯</button>`
                  : perms.can_report_plate_swap
                  ? `<button class="btn btn-xs" data-action="plate-clear" data-printer-id="${escapeHtml(p.printer_id)}">確認換盤清檯</button>`
                  : ''
              }
              ${
                p.state === 'IDLE' && nextQueuedJob && perms.can_manage_dispatch
                  ? `<button class="btn btn-xs btn-cobalt" data-action="job-start" data-job-id="${escapeHtml(nextQueuedJob.job_id)}" title="啟動：${escapeHtml(nextQueuedJob.title)}">啟動下一盤</button>`
                  : ''
              }
              ${
                canOutcome
                  ? `<button class="btn btn-xs btn-green" data-action="job-pass" data-job-id="${escapeHtml(activeJob.job_id)}">成功</button>
                     <button class="btn btn-xs btn-red" data-action="open-rework-modal" data-job-id="${escapeHtml(activeJob.job_id)}">返工</button>`
                  : ''
              }
            </div>
          </div>
        </article>
      `;
    })
    .join('');

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">01</span>
        <span class="panel-title">機台實時狀態</span>
        <span class="panel-sub">P1S · H2S · A1 // BAMBU STUDIO</span>
      </div>
      <div style="display:flex;gap:4px">
        <button class="btn btn-xs" data-action="poll-bambu" ${perms.can_manage_dispatch ? '' : 'disabled'}>輪詢同步</button>
        <button class="btn btn-xs" data-action="demo-tick" ${perms.can_manage_dispatch ? '' : 'disabled'}>演示</button>
      </div>
    </div>
    <div class="printer-stack">${cards || '<div class="empty-cell">暫無機台配置</div>'}</div>
  `;
}
