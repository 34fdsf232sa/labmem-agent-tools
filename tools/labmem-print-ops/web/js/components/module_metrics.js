/* Modules 03 (Hero KPI), 04 (20-slot Matrix), 05 (Hatch Thermal), and 07 (14-LED Spool Vault). */

import { state } from '../store.js';
import { clamp, escapeHtml, num, pixelNumeralSvg } from '../format.js';

export function renderModule03() {
  const host = document.getElementById('module-03');
  if (!host) return;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const jobs = data.jobs || [];
  const spools = data.spools || [];

  const succeeded = jobs.filter((j) => j.status === 'succeeded').length;
  const rework = jobs.filter((j) => j.status === 'rework_required').length;
  const finishedTotal = succeeded + rework;
  const passRate = finishedTotal > 0 ? Math.round((succeeded / finishedTotal) * 1000) / 10 : 100.0;
  const printingPrinters = printers.filter((p) => p.state === 'PRINTING');
  const avgPct = printingPrinters.length
    ? Math.round(
        printingPrinters.reduce((acc, p) => acc + num(p.telemetry?.progress_pct ?? p.telemetry?.mc_percent, 0), 0) /
          printingPrinters.length
      )
    : printers.filter((p) => p.state !== 'OFFLINE').length * 33;

  const isPassMode = state.ui.kpiMode === 'PASS_RATE';
  const heroValueStr = isPassMode ? `${passRate.toFixed(1)}%` : `${clamp(avgPct, 0, 100)}%`;
  const onlineCount = printers.filter((p) => p.state !== 'OFFLINE').length;
  const materialCount = new Set(spools.map((s) => s.material_type)).size;

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">03</span>
        <span class="panel-title">列印良品與進度</span>
        <span class="panel-sub">品質與進度</span>
      </div>
      <div class="panel-tabs">
        <button class="panel-tab ${isPassMode ? 'is-active' : ''}" data-action="set-kpi-mode" data-mode="PASS_RATE">良品率</button>
        <button class="panel-tab ${!isPassMode ? 'is-active' : ''}" data-action="set-kpi-mode" data-mode="AVG_PROGRESS">平均進度</button>
      </div>
    </div>
    <div class="hero-kpi-split">
      <div class="hero-cobalt-box">
        <div class="hero-cobalt-top">
          <span>${isPassMode ? '首盤成品率 · 累計彙總' : '執行機台平均進度'}</span>
          <span class="mono">LATEST</span>
        </div>
        <div class="hero-dotmatrix">${pixelNumeralSvg(heroValueStr, 5, '#00FF7F')}</div>
        <div class="hero-cobalt-sub">${onlineCount}/${printers.length || 3} 線上 · 累計 ${succeeded + rework} 盤</div>
      </div>
      <div class="hero-side-stats">
        <div class="hero-stat-row">
          <div class="hero-stat-lbl"><span>完成盤數</span><span class="mono">PASS</span></div>
          <div class="hero-stat-val tnum">${succeeded}</div>
        </div>
        <div class="hero-stat-row">
          <div class="hero-stat-lbl"><span>返工次數</span><span class="mono">REWORK</span></div>
          <div class="hero-stat-val tnum" style="color:${rework ? 'var(--amber)' : 'var(--ink)'}">${rework}</div>
        </div>
        <div class="hero-stat-row">
          <div class="hero-stat-lbl"><span>耗材種類</span><span class="mono">TYPES</span></div>
          <div class="hero-stat-val tnum">${materialCount} 種 / ${spools.length} 盤</div>
        </div>
      </div>
    </div>
  `;
}

export function renderModule04() {
  const host = document.getElementById('module-04');
  if (!host) return;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const jobs = data.jobs || [];

  const rows = printers
    .map((p) => {
      const pJobs = jobs.filter((j) => j.printer_id === p.printer_id && j.status !== 'cancelled').slice(0, 20);
      const passCount = pJobs.filter((j) => j.status === 'succeeded').length;
      const doneCount = pJobs.filter((j) => j.status === 'succeeded' || j.status === 'rework_required').length;
      const pct = doneCount > 0 ? Math.round((passCount / doneCount) * 100) : 100;
      const cells = Array.from({ length: 20 }, (_, i) => {
        const j = pJobs[i];
        let cls = '';
        if (j) {
          if (j.status === 'succeeded') cls = 'is-green';
          else if (j.status === 'printing') cls = 'is-amber';
          else if (j.status === 'rework_required') cls = 'is-red';
          else if (j.status === 'queued') cls = 'is-cobalt';
        }
        return `<span class="led-cell ${cls}" title="${j ? escapeHtml(`${j.title} [${j.status}]`) : '空閒槽位'}"></span>`;
      }).join('');

      return `
        <div class="matrix-row">
          <div class="matrix-label">
            <span>${escapeHtml(p.printer_id)}</span>
            <span class="matrix-label-en">${escapeHtml(p.active_material || '--')}</span>
          </div>
          <div class="led-strip">${cells}</div>
          <div class="matrix-stat tnum" style="color:${pct >= 80 ? 'var(--green)' : 'var(--amber)'}">${passCount}/${pJobs.length} ${pct}%</div>
        </div>
      `;
    })
    .join('');

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">04</span>
        <span class="panel-title">機台排程與良品矩陣</span>
        <span class="panel-sub">3×20 SLOTS</span>
      </div>
      <span class="mono" style="color:var(--ink3);font-size:10px;white-space:nowrap;flex-shrink:0">綠成 藍排 黃印 紅返</span>
    </div>
    <div class="matrix-body">${rows}</div>
  `;
}

export function renderModule05() {
  const host = document.getElementById('module-05');
  if (!host) return;
  const printers = state.bootstrap?.printers || [];

  const rows = [];
  for (const p of printers) {
    const tel = p.telemetry || {};
    const noz = num(tel.nozzle_temp ?? tel.nozzle_temper, 0);
    const pct = num(tel.progress_pct ?? tel.mc_percent, 0);
    const bed = num(tel.bed_temp ?? tel.bed_temper, 0);
    rows.push(`
      <div class="hatch-row">
        <div class="matrix-label">
          <span>${escapeHtml(p.printer_id)} 噴嘴</span>
          <span class="matrix-label-en">${pct}%</span>
        </div>
        <div class="hatch-track"><div class="hatch-fill" style="width:${clamp((noz / 300) * 100, 0, 100)}%"></div></div>
        <div class="matrix-stat tnum">${noz ? `${noz.toFixed(1)}°C` : '--'}</div>
      </div>
      <div class="hatch-row">
        <div class="matrix-label">
          <span>${escapeHtml(p.printer_id)} 熱床</span>
          <span class="matrix-label-en">BED</span>
        </div>
        <div class="hatch-track"><div class="hatch-fill is-amber" style="width:${clamp((bed / 120) * 100, 0, 100)}%"></div></div>
        <div class="matrix-stat tnum">${bed ? `${bed.toFixed(1)}°C` : '--'}</div>
      </div>
    `);
  }

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">05</span>
        <span class="panel-title">熱端熱床實時監控</span>
        <span class="panel-sub">NOZZLE 0-300°C // BED 0-120°C</span>
      </div>
      <span class="mono" style="color:var(--ink3);font-size:10px;flex-shrink:0">THERMAL</span>
    </div>
    <div class="thermal-body">${rows.join('')}</div>
  `;
}

export function renderModule07() {
  const host = document.getElementById('module-07');
  if (!host) return;
  const data = state.bootstrap || {};
  const spools = data.spools || [];
  const perms = data.permissions || {};
  const materials = ['ALL', ...new Set(spools.map((s) => s.material_type))];

  const filtered = spools.filter((s) => state.ui.vaultFilter === 'ALL' || s.material_type === state.ui.vaultFilter);
  const rows = filtered
    .slice(0, 12)
    .map((s) => {
      const ratio = s.initial_grams > 0 ? clamp(s.remaining_grams / s.initial_grams, 0, 1) : 0;
      const litCells = Math.round(ratio * 14);
      const cellCls = s.is_empty ? 'is-red' : s.is_low ? 'is-amber' : s.mounted_printer_id ? 'is-green' : 'is-indigo';
      const leds = Array.from({ length: 14 }, (_, idx) => `<span class="led-cell ${idx < litCells ? cellCls : ''}"></span>`).join('');
      const mountTag = s.mounted_printer_id ? `@${s.mounted_printer_id}` : s.status === 'drying' ? '烘乾' : '在庫';
      return `
        <div class="vault-spool-row">
          <div class="vault-mat" title="${escapeHtml(`${s.spool_id} · ${s.filament_subtype || s.material_type} · ${s.location}`)}">
            <span class="color-swatch" style="background:${escapeHtml(s.color_hex || '#94a3b8')}"></span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(s.material_type)}</span>
            <span class="mono" style="font-size:9.5px;color:var(--ink3)">${escapeHtml(mountTag)}</span>
          </div>
          <div class="led-strip" style="grid-template-columns:repeat(14, minmax(0, 1fr))">${leds}</div>
          <div class="matrix-stat tnum" style="color:${s.is_low ? 'var(--amber)' : 'var(--ink)'}">${Math.round(s.remaining_grams)}g</div>
          <div style="display:flex;gap:3px">
            ${
              perms.can_manage_consumables
                ? `<button class="btn btn-xs" data-action="open-adjust-spool-modal" data-spool-id="${escapeHtml(s.spool_id)}">餘量</button>
                   <button class="btn btn-xs" data-action="open-mount-spool-modal" data-spool-id="${escapeHtml(s.spool_id)}">掛機</button>`
                : ''
            }
          </div>
        </div>
      `;
    })
    .join('');

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">07</span>
        <span class="panel-title">多材料耗材庫</span>
        <span class="panel-sub">${spools.length} SPOOLS // UNLOCKED</span>
      </div>
      <div style="display:flex;gap:4px">
        ${
          perms.can_manage_consumables
            ? `<button class="btn btn-xs btn-cobalt" data-action="open-add-spool-modal">+ 入庫</button>`
            : ''
        }
      </div>
    </div>
    <div class="vault-body">
      <div class="preset-chips">
        ${materials
          .map(
            (m) =>
              `<button class="preset-chip ${state.ui.vaultFilter === m ? 'is-active' : ''}" data-action="set-vault-filter" data-mat="${escapeHtml(m)}">${escapeHtml(m === 'ALL' ? '全部' : m)}</button>`
          )
          .join('')}
      </div>
      ${rows || '<div class="empty-cell">暫無耗材紀錄</div>'}
    </div>
  `;
}
