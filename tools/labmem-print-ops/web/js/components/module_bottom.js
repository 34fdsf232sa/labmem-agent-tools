/* Module 06: Bottom 4-pane overview (Nozzle/Bed interactive charts, Work Orders, RBAC, Feishu & Ledger). */

import { state, ROLE_META, printerColor } from '../store.js';
import {
  clamp,
  escapeHtml,
  formatDateTime,
  formatShortTime,
  num,
  sb,
} from '../format.js';

const chartModels = new Map();

function buildSparklineChart(chartId, printers, metric, maxY, calloutPrefix) {
  const w = 320;
  const h = 124;
  const padL = 6;
  const padR = 8;
  const padT = 14;
  const padB = 14;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const series = printers.map((p) => {
    const hist = Array.isArray(p.telemetry_history) ? p.telemetry_history : [];
    const pts = hist
      .map((x) => ({ ts: x.ts, val: Number(x[metric]) }))
      .filter((pt) => Number.isFinite(pt.val));
    if (!pts.length) {
      const fallbackKey = metric === 'bed_temp' ? 'bed_temper' : 'nozzle_temper';
      const curVal = p.telemetry?.[metric] ?? p.telemetry?.[fallbackKey];
      if (curVal != null && Number.isFinite(Number(curVal))) {
        pts.push({ ts: p.telemetry?.updated_at || '', val: Number(curVal) });
      }
    }
    return {
      printer_id: p.printer_id,
      color: printerColor(p.printer_id),
      latest: pts.length ? pts[pts.length - 1].val : null,
      points: pts,
    };
  });

  const latestMax = Math.max(0, ...series.map((s) => (s.latest != null ? s.latest : 0)));
  const gridLines = [0.25, 0.5, 0.75]
    .map((r) => {
      const y = (padT + plotH * r).toFixed(1);
      return `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--grid-line)" stroke-dasharray="3,3" stroke-width="1"/>`;
    })
    .join('');

  const paths = [];
  for (const s of series) {
    if (!s.points.length) continue;
    const coords = s.points.map((pt, idx) => {
      const x = s.points.length === 1 ? padL + plotW : padL + (idx / (s.points.length - 1)) * plotW;
      const y = padT + plotH - (clamp(pt.val, 0, maxY) / maxY) * plotH;
      return { x, y, pt };
    });
    s._coords = coords;
    if (coords.length >= 2) {
      paths.push(`<polyline fill="none" stroke="${s.color}" stroke-width="1.6" points="${coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')}" />`);
    }
    const last = coords[coords.length - 1];
    paths.push(`<circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="2.5" fill="${s.color}" />`);
  }

  const refSeries = series.reduce((best, s) => (s.points.length > (best?.points.length || 0) ? s : best), null);
  chartModels.set(chartId, { w, h, padL, padR, padT, plotW, plotH, series, refSeries });

  return {
    latestMax,
    html: `
      <div class="chart-box" data-chart-id="${chartId}">
        <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet">
          ${gridLines}
          ${paths.join('')}
          <line class="chart-crosshair" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="var(--ink3)" stroke-dasharray="2,2" stroke-width="1" style="display:none"/>
          <g class="chart-hover-dots"></g>
        </svg>
        <div class="chart-callout">${calloutPrefix} ${latestMax.toFixed(1)}°C</div>
        <div class="chart-tooltip" hidden></div>
      </div>
    `,
  };
}

function bindHoverTooltips(host) {
  host.querySelectorAll('.chart-box[data-chart-id]').forEach((box) => {
    const id = box.getAttribute('data-chart-id');
    const model = chartModels.get(id);
    if (!model) return;
    const crosshair = box.querySelector('.chart-crosshair');
    const dots = box.querySelector('.chart-hover-dots');
    const tt = box.querySelector('.chart-tooltip');
    const callout = box.querySelector('.chart-callout');
    if (!crosshair || !dots || !tt) return;

    box.addEventListener('pointermove', (ev) => {
      const rect = box.getBoundingClientRect();
      if (!rect.width) return;
      const relX = ((ev.clientX - rect.left) / rect.width) * model.w;
      const cx = clamp(relX, model.padL, model.w - model.padR);
      const ratio = (cx - model.padL) / model.plotW;
      crosshair.setAttribute('x1', cx.toFixed(1));
      crosshair.setAttribute('x2', cx.toFixed(1));
      crosshair.style.display = '';
      if (callout) callout.style.display = 'none';

      const rows = [];
      const circles = [];
      let ts = '';
      if (model.refSeries?.points.length) {
        const refIdx = clamp(Math.round(ratio * (model.refSeries.points.length - 1)), 0, model.refSeries.points.length - 1);
        ts = model.refSeries.points[refIdx]?.ts || '';
      }
      for (const s of model.series) {
        if (!s._coords?.length) continue;
        const idx = clamp(Math.round(ratio * (s._coords.length - 1)), 0, s._coords.length - 1);
        const c = s._coords[idx];
        circles.push(`<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="3" fill="${s.color}" stroke="var(--bg)" stroke-width="1"/>`);
        rows.push(`<div class="chart-tt-row"><span style="color:${s.color}">${escapeHtml(s.printer_id)}</span><span>${c.pt.val.toFixed(1)}°C</span></div>`);
      }
      dots.innerHTML = circles.join('');
      tt.innerHTML = `${ts ? `<div style="color:var(--ink3);margin-bottom:2px">${escapeHtml(formatShortTime(ts))}</div>` : ''}${rows.join('')}`;
      tt.hidden = false;
      const pctLeft = (cx / model.w) * 100;
      if (pctLeft > 58) {
        tt.style.left = 'auto';
        tt.style.right = `${100 - pctLeft + 3}%`;
      } else {
        tt.style.right = 'auto';
        tt.style.left = `${pctLeft + 3}%`;
      }
    });

    box.addEventListener('pointerleave', () => {
      crosshair.style.display = 'none';
      dots.innerHTML = '';
      tt.hidden = true;
      if (callout) callout.style.display = '';
    });
  });
}

export function renderModule06ThermalOnly() {
  if (state.ui.bottomTab !== 'OVERVIEW') return;
  const host = document.getElementById('module-06');
  const nozSlot = host?.querySelector('#m06-noz-pane');
  const bedSlot = host?.querySelector('#m06-bed-pane');
  if (!host || !nozSlot || !bedSlot || !state.bootstrap) return;
  const printers = state.bootstrap.printers || [];
  const noz = buildSparklineChart('noz', printers, 'nozzle_temp', 300, 'MAX');
  const bed = buildSparklineChart('bed', printers, 'bed_temp', 120, 'BED');
  nozSlot.innerHTML = `
    <div class="sub-pane-head">
      <span class="sub-pane-title"><span style="color:var(--green)">—</span> 噴嘴溫度曲線 P1S/H2S/A1</span>
      <span class="sub-pane-metric tnum" style="color:var(--green)">${noz.latestMax.toFixed(1)}°C</span>
    </div>
    ${noz.html}
  `;
  bedSlot.innerHTML = `
    <div class="sub-pane-head">
      <span class="sub-pane-title"><span style="color:var(--amber)">—</span> 熱床溫度曲線 P1S/H2S/A1</span>
      <span class="sub-pane-metric tnum" style="color:var(--amber)">${bed.latestMax.toFixed(1)}°C</span>
    </div>
    ${bed.html}
  `;
  bindHoverTooltips(host);
}

export function renderModule06() {
  const host = document.getElementById('module-06');
  if (!host) return;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const tickets = data.work_orders || [];
  const members = data.members || [];
  const perms = data.permissions || {};
  const bTab = state.ui.bottomTab;

  const tabsHtml = [
    ['OVERVIEW', '綜合四分屏'],
    ['TICKETS', `工單中心 (${tickets.filter((w) => w.status !== 'resolved').length})`],
    ['ACCESS', `RBAC 權限 (${members.length})`],
    ['FEISHU', '飛書卡片與消耗紀錄'],
  ]
    .map(
      ([id, lbl]) =>
        `<button class="panel-tab ${bTab === id ? 'is-active' : ''}" data-action="set-bottom-tab" data-tab="${id}">${lbl}</button>`
    )
    .join('');

  let bodyHtml = '';

  if (bTab === 'OVERVIEW') {
    const noz = buildSparklineChart('noz', printers, 'nozzle_temp', 300, 'MAX');
    const bed = buildSparklineChart('bed', printers, 'bed_temp', 120, 'BED');
    const openTickets = tickets.filter((w) => w.status !== 'resolved');
    const ticketItems = (openTickets.length ? openTickets : tickets)
      .slice(0, 6)
      .map((w) => {
        const sevCls = w.severity === 'critical' ? 'sev-critical' : w.severity === 'warn' ? 'sev-warn' : '';
        return `
          <div class="wo-mini-item ${sevCls}">
            <div style="display:flex;justify-content:space-between;gap:6px;align-items:center">
              <span style="font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(w.title)}</span>
              ${w.status === 'resolved' ? sb('已解決', 'sb-soft-green') : sb(w.severity.toUpperCase(), w.severity === 'critical' ? 'sb-red' : 'sb-amber')}
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;font-size:10.5px;color:var(--ink2)">
              <span>${escapeHtml(w.from_name || 'Sentinel')} → ${escapeHtml((w.to_members || []).map((m) => m.display_name).join(',') || '組長')}</span>
              ${
                w.status !== 'resolved'
                  ? `<span>
                       ${w.status === 'open' ? `<button class="btn btn-xs" data-action="wo-ack" data-ticket-id="${escapeHtml(w.ticket_id)}">確認</button>` : ''}
                       <button class="btn btn-xs btn-green" data-action="wo-resolve" data-ticket-id="${escapeHtml(w.ticket_id)}">解決</button>
                     </span>`
                  : ''
              }
            </div>
          </div>
        `;
      })
      .join('');

    const rosterItems = members
      .slice(0, 6)
      .map((m) => {
        const rChips = (m.roles || []).map((r) => sb(ROLE_META[r]?.code || r, ROLE_META[r]?.cls || 'sb-outline')).join(' ');
        return `
          <div class="rbac-mini-item">
            <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
              <span style="font-weight:700">${escapeHtml(m.display_name)}</span>
              <span class="mono" style="font-size:10px;color:var(--ink3);margin-left:4px">${escapeHtml((m.tags || []).join('/'))}</span>
            </div>
            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;justify-content:flex-end">
              ${rChips}
              ${
                perms.can_manage_system
                  ? `<button class="btn btn-xs" data-action="open-member-roles-modal" data-feishu-id="${escapeHtml(m.feishu_id)}">改權</button>`
                  : ''
              }
            </div>
          </div>
        `;
      })
      .join('');

    bodyHtml = `
      <div class="bottom-four-grid">
        <div id="m06-noz-pane" class="sub-pane">
          <div class="sub-pane-head">
            <span class="sub-pane-title"><span style="color:var(--green)">—</span> 噴嘴溫度曲線 P1S/H2S/A1</span>
            <span class="sub-pane-metric tnum" style="color:var(--green)">${noz.latestMax.toFixed(1)}°C</span>
          </div>
          ${noz.html}
        </div>

        <div id="m06-bed-pane" class="sub-pane">
          <div class="sub-pane-head">
            <span class="sub-pane-title"><span style="color:var(--amber)">—</span> 熱床溫度曲線 P1S/H2S/A1</span>
            <span class="sub-pane-metric tnum" style="color:var(--amber)">${bed.latestMax.toFixed(1)}°C</span>
          </div>
          ${bed.html}
        </div>

        <div class="sub-pane">
          <div class="sub-pane-head">
            <span class="sub-pane-title"><span style="color:var(--magenta)">—</span> 協同工單 &amp; 炒麵告警</span>
            <span class="sub-pane-metric tnum" style="color:${openTickets.length ? 'var(--amber)' : 'var(--green)'}">${openTickets.length} OPEN</span>
          </div>
          <div class="wo-mini-list">${ticketItems || '<div class="empty-cell">暫無待辦工單</div>'}</div>
        </div>

        <div class="sub-pane">
          <div class="sub-pane-head">
            <span class="sub-pane-title"><span style="color:var(--indigo)">—</span> RBAC 成員權限矩陣</span>
            <span class="sub-pane-metric tnum">${members.length} 人</span>
          </div>
          <div class="rbac-mini-list">${rosterItems || '<div class="empty-cell">暫無成員</div>'}</div>
        </div>
      </div>
    `;
  } else if (bTab === 'TICKETS') {
    const items = tickets
      .map(
        (w) => `
          <div class="wo-mini-item ${w.severity === 'critical' ? 'sev-critical' : w.severity === 'warn' ? 'sev-warn' : ''}">
            <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;flex-wrap:wrap">
              <span><strong>${escapeHtml(w.ticket_id)}</strong> · ${escapeHtml(w.title)}</span>
              <span style="display:flex;gap:4px">${sb(w.kind, 'sb-outline')} ${sb(w.status, w.status === 'resolved' ? 'sb-soft-green' : 'sb-amber')}</span>
            </div>
            <div style="color:var(--ink2)">${escapeHtml(w.description || '無補充說明')}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;color:var(--ink3);font-size:10.5px;flex-wrap:wrap;gap:6px">
              <span>發起: ${escapeHtml(w.from_name || '系統')} → 接收: ${escapeHtml((w.to_members || []).map((m) => m.display_name).join(', '))} · ${formatDateTime(w.created_at)}</span>
              ${
                w.status !== 'resolved'
                  ? `<span style="display:flex;gap:4px"><button class="btn btn-xs" data-action="wo-ack" data-ticket-id="${escapeHtml(w.ticket_id)}">確認收到</button><button class="btn btn-xs btn-green" data-action="wo-resolve" data-ticket-id="${escapeHtml(w.ticket_id)}">標記解決</button></span>`
                  : `<span>解決人: ${escapeHtml(w.resolved_by_name || w.resolved_by || '--')}</span>`
              }
            </div>
          </div>
        `
      )
      .join('');
    bodyHtml = `<div style="padding:10px;display:flex;flex-direction:column;gap:6px">${items || '<div class="empty-cell">暫無工單</div>'}</div>`;
  } else if (bTab === 'ACCESS') {
    const memberRows = members
      .map((m) => {
        const badges = (m.roles || []).map((r) => sb(ROLE_META[r]?.label || r, ROLE_META[r]?.cls || 'sb-outline')).join(' ');
        return `
          <div class="rbac-mini-item">
            <div style="min-width:0">
              <strong>${escapeHtml(m.display_name)}</strong>
              <span class="mono" style="color:var(--ink3);font-size:10.5px;margin-left:6px;word-break:break-all">${escapeHtml(m.feishu_id)}</span>
            </div>
            <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
              ${badges}
              ${
                perms.can_manage_system
                  ? `<button class="btn btn-xs" data-action="open-member-roles-modal" data-feishu-id="${escapeHtml(m.feishu_id)}">編輯角色</button>`
                  : ''
              }
            </div>
          </div>
        `;
      })
      .join('');
    bodyHtml = `
      <div style="padding:10px;display:flex;flex-direction:column;gap:8px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="color:var(--ink2)">管理員可配置機械組成員與換盤員／守護者；換盤員不可改派單與耗材，工單僅限發給隊長與機械組長。</span>
          ${perms.can_manage_system ? `<button class="btn btn-xs btn-cobalt" data-action="open-add-member-modal">+ 新增成員</button>` : ''}
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:6px">${memberRows}</div>
      </div>
    `;
  } else if (bTab === 'FEISHU') {
    const ledger = (data.recent_ledger || []).slice(0, 12);
    const feishuSummary = data.feishu_config_summary || {};
    bodyHtml = `
      <div class="expanded-pane-grid">
        <div class="sub-pane">
          <div class="sub-pane-head">
            <span class="sub-pane-title">飛書群 Bot &amp; CardKit 2.0 聯動</span>
            <button class="btn btn-xs btn-cobalt" data-action="open-feishu-modal">預覽 / 推送卡片</button>
          </div>
          <div style="color:var(--ink2)">${escapeHtml(feishuSummary.sync_note || '')}</div>
          <div class="mono" style="font-size:10.5px;color:var(--ink3)">
            GROUP=${feishuSummary.group_configured ? 'YES' : 'NO'} · BOT=${feishuSummary.openclaw_configured ? 'YES' : 'NO'} · WEBHOOK=${feishuSummary.webhook_configured ? 'YES' : 'NO'}
          </div>
        </div>
        <div class="sub-pane">
          <div class="sub-pane-head"><span class="sub-pane-title">最近耗材消耗紀錄</span><span class="mono">${ledger.length} 筆</span></div>
          <div style="overflow:auto;max-height:160px">
            ${ledger
              .map(
                (l) =>
                  `<div class="mono" style="font-size:10.5px;padding:3px 0;border-bottom:1px solid var(--grid-line)">
                    ${escapeHtml(l.spool_id)} ${l.delta_grams >= 0 ? '+' : ''}${num(l.delta_grams).toFixed(1)}g → 餘 ${num(l.remaining_after).toFixed(1)}g [${escapeHtml(l.reason)}] ${escapeHtml(l.actor_name || '')}
                  </div>`
              )
              .join('') || '<div class="empty-cell">暫無扣料紀錄</div>'}
          </div>
        </div>
      </div>
    `;
  }

  host.innerHTML = `
    <div class="panel-head">
      <div class="panel-head-left">
        <span class="panel-idx">06</span>
        <span class="panel-title">實時曲線 · 工單協同與權限</span>
        <span class="panel-sub">TELEMETRY // WORK ORDERS // ACCESS</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0">
        ${perms.can_send_keeper_work_order ? `<button class="btn btn-xs btn-amber" data-action="open-wo-modal">+ 發工單</button>` : ''}
        <div class="panel-tabs">${tabsHtml}</div>
      </div>
    </div>
    ${bodyHtml}
  `;

  if (bTab === 'OVERVIEW') {
    bindHoverTooltips(host);
  }
}
