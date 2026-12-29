/* 0px HUD Modals, Auth Gate, and structured Job Detail view (with collapsible raw JSON). */

import { state, ALL_ROLES, ROLE_META, REWORK_REASONS, WORK_ORDER_KINDS } from '../store.js';
import { apiUrl } from '../api.js';
import {
  escapeHtml,
  formatDateTime,
  formatDuration,
  jobStatusSb,
  num,
  parseHoldTitle,
  sb,
} from '../format.js';

function modalWrap(title, bodyHtml) {
  return `
    <div class="modal-dialog" role="dialog" aria-modal="true" aria-label="${escapeHtml(title)}">
      <div class="panel-head">
        <div class="panel-head-left">
          <span class="panel-idx">OP</span>
          <span class="panel-title">${escapeHtml(title)}</span>
        </div>
        <button class="btn btn-xs" data-action="close-modal">關閉</button>
      </div>
      <div class="modal-body">${bodyHtml}</div>
    </div>
  `;
}

export function renderToasts() {
  const rail = document.getElementById('toast-rail');
  if (!rail) return;
  rail.innerHTML = state.toasts
    .map(
      (t) => `<div class="toast-item ${t.isError ? 'is-error' : ''}">
        <span>${escapeHtml(t.message)}</span>
        <button class="btn btn-xs" data-action="dismiss-toast" data-id="${t.id}">✕</button>
      </div>`
    )
    .join('');
}

export function renderModal() {
  const root = document.getElementById('modal-root');
  if (!root) return;
  const m = state.ui.modal;
  if (!m) {
    root.hidden = true;
    root.innerHTML = '';
    return;
  }
  root.hidden = false;
  const data = state.bootstrap || {};
  const printers = data.printers || [];
  const spools = data.spools || [];
  const members = data.members || [];
  const perms = data.permissions || {};
  const matTypes = data.material_types || ['ABS', 'PETG', 'PETG-HF', 'PLA', 'PLA-CF', 'PETG-CF', 'PA-CF', 'TPU 95A', 'ASA'];

  if (m.type === 'switch_filament') {
    const p = printers.find((x) => x.printer_id === m.printerId) || printers[0];
    const presetHtml = matTypes
      .map(
        (mat) =>
          `<button type="button" class="preset-chip" data-action="fill-filament-preset" data-mat="${escapeHtml(mat)}">${escapeHtml(mat)}</button>`
      )
      .join('');
    const spoolOpts = [
      '<option value="">僅更新機台當前耗材（不改動掛盤）</option>',
      ...spools.map(
        (s) =>
          `<option value="${escapeHtml(s.spool_id)}">${escapeHtml(s.spool_id)} · ${escapeHtml(s.material_type)} (${Math.round(s.remaining_grams)}g · ${escapeHtml(s.color || '')})</option>`
      ),
    ].join('');

    root.innerHTML = modalWrap(
      `切換機台當前耗材 · ${p.printer_id}`,
      `
      <div style="color:var(--ink2)">耗材不與印表機綁定；可由隊長／機械組員手動切換，或由 Bambu Studio 遙測實時覆蓋同步。</div>
      <form data-action="submit-filament" data-printer-id="${escapeHtml(p.printer_id)}" class="form-grid">
        <div class="form-field full">
          <span class="form-lbl">快選常見材料</span>
          <div class="preset-chips">${presetHtml}</div>
        </div>
        <div class="form-field">
          <span class="form-lbl">材料類型 *</span>
          <input class="hud-input" id="fil-mat" name="material_type" required value="${escapeHtml(p.active_material || 'PETG')}">
        </div>
        <div class="form-field">
          <span class="form-lbl">細分型號 SUBTYPE</span>
          <input class="hud-input" id="fil-sub" name="filament_subtype" value="${escapeHtml(p.active_filament_subtype || '')}" placeholder="如 Bambu PETG HF">
        </div>
        <div class="form-field">
          <span class="form-lbl">顏色名稱</span>
          <input class="hud-input" name="color" value="${escapeHtml(p.active_color || '')}" placeholder="如 Matte Black">
        </div>
        <div class="form-field">
          <span class="form-lbl">關聯料盤 SPOOL（可選掛載）</span>
          <select class="hud-select" name="spool_id">${spoolOpts}</select>
        </div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">確認套用到 ${escapeHtml(p.printer_id)}</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'create_job' || m.type === 'edit_job') {
    const job = m.job || {};
    const isEdit = m.type === 'edit_job';
    const defPid = job.printer_id || printers[0]?.printer_id || 'P1S';
    const matOpts = matTypes
      .map((mat) => `<option value="${escapeHtml(mat)}" ${(job.material_type || '') === mat ? 'selected' : ''}>${escapeHtml(mat)}</option>`)
      .join('');
    const printerOpts = printers
      .map((p) => `<option value="${escapeHtml(p.printer_id)}" ${defPid === p.printer_id ? 'selected' : ''}>${escapeHtml(p.printer_id)} (當前裝料: ${escapeHtml(p.active_material || '--')})</option>`)
      .join('');
    root.innerHTML = modalWrap(
      isEdit ? `編輯／改派任務 · ${job.job_id}` : '新建 3D 列印排程任務',
      `
      <form data-action="submit-job" data-job-id="${escapeHtml(job.job_id || '')}" class="form-grid">
        <div class="form-field full"><span class="form-lbl">任務標題 *</span><input class="hud-input" name="title" required value="${escapeHtml(job.title || '')}" placeholder="如 重裝輪腿前臂左"></div>
        <div class="form-field"><span class="form-lbl">目標印表機 *</span><select class="hud-select" name="printer_id">${printerOpts}</select></div>
        <div class="form-field"><span class="form-lbl">優先順序</span><select class="hud-select" name="priority">
          <option value="urgent" ${job.priority === 'urgent' ? 'selected' : ''}>URGENT 緊急</option>
          <option value="high" ${job.priority === 'high' ? 'selected' : ''}>HIGH 高</option>
          <option value="normal" ${!job.priority || job.priority === 'normal' ? 'selected' : ''}>NORMAL 一般</option>
          <option value="low" ${job.priority === 'low' ? 'selected' : ''}>LOW 低</option>
        </select></div>
        <div class="form-field"><span class="form-lbl">所需材料（不符僅提醒）</span>
          <input class="hud-input" list="mat-datalist" name="material_type" value="${escapeHtml(job.material_type || '')}" placeholder="留空按機台當前耗材">
          <datalist id="mat-datalist">${matOpts}</datalist>
        </div>
        <div class="form-field"><span class="form-lbl">耗材細分型號</span><input class="hud-input" name="filament_subtype" value="${escapeHtml(job.filament_subtype || '')}" placeholder="如 Bambu ABS"></div>
        <div class="form-field"><span class="form-lbl">整車分類 VEHICLE</span><select class="hud-select" name="vehicle">
          <option value="">不指定</option>
          <option value="heavy" ${job.vehicle === 'heavy' ? 'selected' : ''}>heavy 重裝</option>
          <option value="sentry" ${job.vehicle === 'sentry' ? 'selected' : ''}>sentry 哨兵</option>
        </select></div>
        <div class="form-field"><span class="form-lbl">零件編號 PART CODE</span><input class="hud-input" name="part_code" value="${escapeHtml(job.part_code || '')}"></div>
        <div class="form-field"><span class="form-lbl">預估用料 (g)</span><input class="hud-input" type="number" step="0.1" name="estimated_grams" value="${job.estimated_grams ?? 45}"></div>
        <div class="form-field"><span class="form-lbl">預估耗時 (min)</span><input class="hud-input" type="number" name="estimated_min" value="${job.estimated_min ?? 60}"></div>
        <div class="form-field"><span class="form-lbl">子系統</span><input class="hud-input" name="subsystem" value="${escapeHtml(job.subsystem || '')}"></div>
        <div class="form-field"><span class="form-lbl">版本號</span><input class="hud-input" name="revision" value="${escapeHtml(job.revision || '')}"></div>
        <div class="form-field full"><span class="form-lbl">備註 NOTES</span><input class="hud-input" name="notes" value="${escapeHtml(job.notes || '')}"></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">${isEdit ? '儲存改派' : '加入排程佇列'}</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'import_manifest') {
    root.innerHTML = modalWrap(
      '批次匯入切片清單 (3-Printer Manifest / release_manifest.json)',
      `
      <form data-action="submit-import" class="form-grid">
        <div class="form-field full"><span class="form-lbl">清單路徑（JSON／CSV）</span><input class="hud-input" name="manifest_path" placeholder="如 /path/to/print_ops_jobs_manifest.json"></div>
        <div class="form-field"><span class="form-lbl">批次號 BATCH ID</span><input class="hud-input" name="batch_id" placeholder="留空自動識別"></div>
        <div class="form-field"><span class="form-lbl">說明</span><div style="font-size:11px;color:var(--ink2)">自動歸一 P1S／H2S／A1，並按 (batch_id, plate_name, threemf_path) 冪等去重。</div></div>
        <div class="form-field full"><span class="form-lbl">或直接貼上 JSON／CSV 文字</span><textarea class="hud-textarea" name="raw_text" rows="6" placeholder='{"jobs": [...]} 或 title,printer_id,...'></textarea></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">執行匯入</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'rework') {
    const job = (data.jobs || []).find((x) => x.job_id === m.jobId) || {};
    root.innerHTML = modalWrap(
      `報返工 · ${job.job_id}`,
      `
      <form data-action="submit-rework" data-job-id="${escapeHtml(job.job_id)}" class="form-grid">
        <div class="form-field"><span class="form-lbl">返工原因 *</span><select class="hud-select" name="rework_reason">${REWORK_REASONS.map((r) => `<option value="${r.value}">${escapeHtml(r.label)}</option>`).join('')}</select></div>
        <div class="form-field"><span class="form-lbl">實際廢料耗材 (g)</span><input class="hud-input" type="number" step="0.1" name="actual_grams" value="${job.estimated_grams ?? 0}"></div>
        <div class="form-field full"><span class="form-lbl">QA 返工說明</span><input class="hud-input" name="qa_note" placeholder="如 首層脫底／翹邊／尺寸偏差"></div>
        <div class="form-field full">
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="notify_leads" checked> 自動建立高危返工工單通知隊長與機械組長</label>
          ${perms.can_manage_dispatch ? `<label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="create_rework_job" checked> 同步在排程佇列建立關聯返工任務</label>` : ''}
        </div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-red">確認標記返工</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'work_order') {
    const canAny = Boolean(perms.can_send_any_work_order);
    const eligibleRecipients = members.filter((mem) => {
      if (!mem.active) return false;
      if (canAny) return true;
      const r = new Set(mem.roles || []);
      return r.has('captain') || r.has('mech_lead');
    });
    const recHtml = eligibleRecipients
      .map(
        (mem, idx) =>
          `<label style="display:inline-flex;align-items:center;gap:4px;border:1px solid var(--grid-line);padding:4px 8px;background:var(--surface-raised)">
            <input type="checkbox" name="to_member_ids" value="${escapeHtml(mem.feishu_id)}" ${!canAny || idx === 0 ? 'checked' : ''}>
            <span>${escapeHtml(mem.display_name)}</span>
          </label>`
      )
      .join(' ');
    root.innerHTML = modalWrap(
      '發起車間協同工單',
      `
      ${!canAny ? sb('當前角色為換盤員／守護者：僅可發送給隊長或機械組長', 'sb-soft-amber') : ''}
      <form data-action="submit-work-order" class="form-grid">
        <div class="form-field full"><span class="form-lbl">工單標題 *</span><input class="hud-input" name="title" required placeholder="如 P1S 熱床換盤完成／噴嘴疑似堵塞"></div>
        <div class="form-field"><span class="form-lbl">類型</span><select class="hud-select" name="kind">${WORK_ORDER_KINDS.map((k) => `<option value="${k.value}">${escapeHtml(k.label)}</option>`).join('')}</select></div>
        <div class="form-field"><span class="form-lbl">嚴重級別</span><select class="hud-select" name="severity">
          <option value="info">INFO 通知</option>
          <option value="warn" selected>WARN 警告</option>
          <option value="critical">CRITICAL 緊急</option>
        </select></div>
        <div class="form-field"><span class="form-lbl">關聯機台</span><select class="hud-select" name="printer_id">
          <option value="">不關聯</option>${printers.map((p) => `<option value="${escapeHtml(p.printer_id)}">${escapeHtml(p.printer_id)}</option>`).join('')}
        </select></div>
        <div class="form-field full"><span class="form-lbl">接收人</span><div style="display:flex;gap:5px;flex-wrap:wrap">${recHtml}</div></div>
        <div class="form-field full"><span class="form-lbl">詳細描述</span><textarea class="hud-textarea" name="description" rows="3"></textarea></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">發送工單</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'spool_add') {
    root.innerHTML = modalWrap(
      '耗材入庫／新增料盤',
      `
      <form data-action="submit-spool-add" class="form-grid">
        <div class="form-field"><span class="form-lbl">材料類型 *</span><input class="hud-input" list="add-mat-list" name="material_type" required value="PETG-HF"><datalist id="add-mat-list">${matTypes.map((x) => `<option value="${escapeHtml(x)}">`).join('')}</datalist></div>
        <div class="form-field"><span class="form-lbl">細分型號</span><input class="hud-input" name="filament_subtype" placeholder="如 Bambu PETG HF"></div>
        <div class="form-field"><span class="form-lbl">品牌</span><input class="hud-input" name="brand" value="Bambu Lab"></div>
        <div class="form-field"><span class="form-lbl">顏色</span><input class="hud-input" name="color" value="Black"></div>
        <div class="form-field"><span class="form-lbl">顏色 HEX</span><input class="hud-input mono" name="color_hex" value="#00E676"></div>
        <div class="form-field"><span class="form-lbl">淨重 (g)</span><input class="hud-input" type="number" name="initial_grams" value="1000"></div>
        <div class="form-field"><span class="form-lbl">預警閾值 (g)</span><input class="hud-input" type="number" name="low_threshold_grams" value="200"></div>
        <div class="form-field"><span class="form-lbl">存放／掛載機台</span><select class="hud-select" name="mounted_printer_id">
          <option value="">入庫備用（不掛機）</option>${printers.map((p) => `<option value="${escapeHtml(p.printer_id)}">直接掛載到 ${escapeHtml(p.printer_id)}</option>`).join('')}
        </select></div>
        <div class="form-field full"><span class="form-lbl">庫位</span><input class="hud-input" name="location" value="實驗室防潮箱"></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">確認入庫</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'spool_adjust') {
    const s = spools.find((x) => x.spool_id === m.spoolId) || {};
    root.innerHTML = modalWrap(
      `餘量校準 · ${s.spool_id}`,
      `
      <form data-action="submit-spool-adjust" data-spool-id="${escapeHtml(s.spool_id)}" class="form-grid">
        <div class="form-field"><span class="form-lbl">當前餘量 (g)</span><input class="hud-input mono" disabled value="${s.remaining_grams}"></div>
        <div class="form-field"><span class="form-lbl">校準後實際剩餘 (g) *</span><input class="hud-input mono" type="number" step="0.1" name="remaining_grams" required value="${s.remaining_grams}"></div>
        <div class="form-field full"><span class="form-lbl">原因</span><input class="hud-input" name="reason" value="稱重校準"></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">儲存餘量</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'spool_mount') {
    const s = spools.find((x) => x.spool_id === m.spoolId) || {};
    root.innerHTML = modalWrap(
      `料盤掛機／換機 · ${s.spool_id}`,
      `
      <form data-action="submit-spool-mount" data-spool-id="${escapeHtml(s.spool_id)}" class="form-grid">
        <div class="form-field full"><span class="form-lbl">目標機台（自動同步機台當前耗材）</span>
          <select class="hud-select" name="mounted_printer_id">
            <option value="">自機台卸載（放回庫房）</option>
            ${printers.map((p) => `<option value="${escapeHtml(p.printer_id)}" ${s.mounted_printer_id === p.printer_id ? 'selected' : ''}>掛載到 ${escapeHtml(p.printer_id)} (${escapeHtml(p.name)})</option>`).join('')}
          </select>
        </div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">確認</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'member_roles' || m.type === 'member_add') {
    const mem = m.type === 'member_roles' ? members.find((x) => x.feishu_id === m.feishuId) || {} : {};
    const curRoles = new Set(mem.roles || ['keeper']);
    const checks = ALL_ROLES.map(
      (r) => `<label style="display:inline-flex;align-items:center;gap:4px;border:1px solid var(--grid-line);padding:4px 8px;background:var(--surface-raised)">
        <input type="checkbox" name="roles" value="${r}" ${curRoles.has(r) ? 'checked' : ''}> ${escapeHtml(ROLE_META[r].label)} (${r})
      </label>`
    ).join(' ');
    root.innerHTML = modalWrap(
      m.type === 'member_roles' ? `修改成員角色 · ${mem.display_name}` : '新增／更新團隊成員權限',
      `
      <form data-action="submit-member" data-mode="${m.type}" data-feishu-id="${escapeHtml(mem.feishu_id || '')}" class="form-grid">
        ${
          m.type === 'member_add'
            ? `<div class="form-field"><span class="form-lbl">飛書 Open ID *</span><input class="hud-input mono" name="feishu_id" required placeholder="ou_..."></div>
               <div class="form-field"><span class="form-lbl">顯示名稱 *</span><input class="hud-input" name="display_name" required></div>`
            : `<div class="form-field full"><div class="mono">飛書 ID: ${escapeHtml(mem.feishu_id)}</div></div>`
        }
        <div class="form-field full"><span class="form-lbl">分配角色（系統保護最後 1 名活躍 admin）</span><div style="display:flex;gap:5px;flex-wrap:wrap">${checks}</div></div>
        <div class="form-field full" style="flex-direction:row;justify-content:flex-end;gap:6px">
          <button type="button" class="btn" data-action="close-modal">取消</button>
          <button type="submit" class="btn btn-cobalt">儲存權限</button>
        </div>
      </form>
      `
    );
    return;
  }

  if (m.type === 'feishu_card') {
    const jsonPreview = m.cardPayload ? JSON.stringify(m.cardPayload, null, 2) : '載入中…';
    root.innerHTML = modalWrap(
      'Feishu CardKit 2.0 預覽與推送',
      `
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
        <button class="btn btn-xs" data-action="preview-feishu-fleet">重新整理列印狀態卡片 JSON</button>
        ${perms.can_broadcast_cards ? `<button class="btn btn-xs btn-amber" data-action="broadcast-feishu" data-dry="true">模擬推送 (Dry-Run)</button>` : ''}
        ${perms.can_broadcast_cards ? `<button class="btn btn-xs btn-cobalt" data-action="broadcast-feishu" data-dry="false">實發到工作群</button>` : ''}
      </div>
      <pre class="json-terminal">${escapeHtml(jsonPreview)}</pre>
      `
    );
    return;
  }

  if (m.type === 'job_detail') {
    const j = (data.jobs || []).find((x) => x.job_id === m.jobId);
    if (!j) {
      root.innerHTML = modalWrap('任務詳情', '<div class="empty-cell">找不到此任務</div>');
      return;
    }
    const hold = parseHoldTitle(j.title);
    const kv = [
      ['JOB ID', j.job_id],
      ['機台', j.printer_id],
      ['車型 / 子系統', `${j.vehicle === 'heavy' ? 'HEAVY 重裝' : j.vehicle === 'sentry' ? 'SENTRY 哨兵' : '--'} · ${j.subsystem || '--'}`],
      ['材料', `${j.material_type || '預設'}${j.filament_subtype ? ` · ${j.filament_subtype}` : ''}`],
      ['預估用料 / 時長', `${num(j.estimated_grams).toFixed(1)}g / ${formatDuration(j.estimated_min)}`],
      ['盤次 / 序號', `盤 ${j.plate_index}/${j.plate_total} · #${j.queue_order}`],
      ['零件編號', j.part_code || '--'],
      ['更新時間', formatDateTime(j.updated_at)],
    ];
    if (j.actual_grams) kv.push(['實際用料', `${num(j.actual_grams).toFixed(1)}g`]);
    if (j.rework_reason) kv.push(['返工原因', `${j.rework_reason} (×${j.rework_count})`]);

    root.innerHTML = modalWrap(
      `任務詳情 · ${j.job_id}`,
      `
      <div style="display:flex;gap:5px;flex-wrap:wrap;align-items:center">
        ${jobStatusSb(j.status)}
        ${hold.isHold ? sb('暫緩', 'sb-amber') : ''}
        ${j.material_mismatch_warning ? sb(`需換料 ${j.printer_active_material || ''}→${j.material_type || ''}`, 'sb-soft-amber') : ''}
      </div>
      <div style="font-weight:700;font-size:13.5px;overflow-wrap:anywhere">${escapeHtml(hold.cleanTitle)}</div>
      ${j.preview_image_path ? `<img class="detail-preview" src="${apiUrl(`/api/jobs/${encodeURIComponent(j.job_id)}/preview`)}" alt="plate preview">` : ''}
      <div class="detail-grid">
        ${kv.map(([k, v]) => `<div class="detail-kv"><span class="detail-k">${escapeHtml(k)}</span><span class="detail-v mono">${escapeHtml(v)}</span></div>`).join('')}
      </div>
      ${j.plate_name ? `<div class="detail-kv"><span class="detail-k">PLATE FILE</span><span class="detail-v mono">${escapeHtml(j.plate_name)}</span></div>` : ''}
      ${j.qa_note ? `<div class="detail-kv"><span class="detail-k">QA NOTE</span><span class="detail-v">${escapeHtml(j.qa_note)}</span></div>` : ''}
      ${j.notes ? `<div class="detail-kv"><span class="detail-k">NOTES</span><span class="detail-v">${escapeHtml(j.notes)}</span></div>` : ''}
      <details class="raw-json">
        <summary>▸ 檢視原始 JSON</summary>
        <pre class="json-terminal">${escapeHtml(JSON.stringify(j, null, 2))}</pre>
      </details>
      `
    );
    return;
  }

  if (m.type === 'auth_login') {
    const errHtml = state.auth.error
      ? `<div class="sb sb-red" style="padding:6px 8px;display:block">${escapeHtml(state.auth.error)}</div>`
      : '';
    root.innerHTML = `
      <div class="modal-dialog" style="max-width:420px;width:92vw">
        <div class="panel-head">
          <div class="panel-head-left">
            <span class="panel-idx">AUTH</span>
            <span class="panel-title">初音重工 · 3D列印管理存取驗證</span>
          </div>
        </div>
        <div class="modal-body">
          <form data-action="submit-auth-login" class="form-grid">
            <div class="form-field full">
              <span class="form-lbl">請輸入隊內存取口令（登入後瀏覽器記住 30 天）</span>
              <input class="hud-input" type="password" name="passcode" autocomplete="current-password" required autofocus placeholder="輸入隊內口令">
            </div>
            ${errHtml ? `<div class="form-field full">${errHtml}</div>` : ''}
            <div class="form-field full" style="flex-direction:row;justify-content:flex-end">
              <button type="submit" class="btn btn-cobalt">解鎖控制台</button>
            </div>
          </form>
        </div>
      </div>
    `;
    const pwdInput = root.querySelector('input[name="passcode"]');
    if (pwdInput) pwdInput.focus();
    return;
  }

  if (m.type === 'preview_image') {
    root.innerHTML = modalWrap(
      `切片預覽 · ${m.jobId}`,
      `<img class="detail-preview" src="${apiUrl(`/api/jobs/${encodeURIComponent(m.jobId)}/preview`)}" alt="plate preview" style="max-height:70dvh">`
    );
  }
}
