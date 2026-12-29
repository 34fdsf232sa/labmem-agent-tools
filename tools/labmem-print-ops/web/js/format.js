/* Formatting helpers, 5x7 dot-matrix pixel font, status blocks, and official brand mark. */

export const PIXEL_FONT_5X7 = {
  '0': [0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110],
  '1': [0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110],
  '2': [0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111],
  '3': [0b11111, 0b00010, 0b00100, 0b00110, 0b00001, 0b10001, 0b01110],
  '4': [0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010],
  '5': [0b11111, 0b10000, 0b11110, 0b00001, 0b00001, 0b10001, 0b01110],
  '6': [0b00110, 0b01000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110],
  '7': [0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000],
  '8': [0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110],
  '9': [0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00010, 0b01100],
  '%': [0b11001, 0b11010, 0b00010, 0b00100, 0b01000, 0b01011, 0b10011],
  '.': [0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b01100, 0b01100],
  '-': [0b00000, 0b00000, 0b00000, 0b11111, 0b00000, 0b00000, 0b00000],
  ' ': [0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000],
};

export function hatsuneBrandWordmarkSvg(className = 'brand-wordmark-svg') {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 442 108" fill="#FFFFFF" class="${className}" role="img" aria-label="初音重工">
    <path id="glyph-初" transform="translate(0 4)" d="M13 0h18v13h-18ZM1 13h40v16h-40ZM23 28h18v10h-18ZM15 37h18v10h-18ZM7 46h18v10h-18ZM1 55h18v12h-18ZM14 46h17v54h-17ZM36 42h9v10h-9ZM30 52h10v11h-10ZM36 63h9v10h-9ZM45 3h54v18h-54ZM80 20h19v79h-19ZM68 81h15v18h-15ZM53 20h18v45h-18ZM48 65h18v17h-18ZM37 82h20v18h-20Z"/>
    <path id="glyph-音" transform="translate(114 4)" d="M39 0h22v7h-22ZM4 7h92v14h-92ZM17 19h19v13h-19ZM64 19h19v13h-19ZM0 30h100v14h-100ZM7 48h86v51h-86ZM27 60v7h46v-7ZM27 79v7h46v-7Z"/>
    <path id="glyph-重" transform="translate(228 0)" d="M6 30h88v44h-88ZM6 0h88v10h-88ZM0 15h100v10h-100ZM39 8h22v92h-22ZM5 80h90v10h-90ZM0 96h100v12h-100ZM24 39v8h52v-8ZM24 57v8h52v-8Z"/>
    <path id="glyph-工" transform="translate(342 4)" d="M4 4h92v23h-92ZM0 73h100v23h-100ZM37 23h26v55h-26Z"/>
  </svg>`;
}

export function pixelNumeralSvg(text, cellPx = 5, color = '#00FF7F') {
  const chars = String(text || '0').split('');
  const cols = chars.length * 6 - 1;
  const w = Math.max(1, cols * cellPx);
  const h = 7 * cellPx;
  const rects = [];
  let cx = 0;
  for (const ch of chars) {
    const bmp = PIXEL_FONT_5X7[ch] || PIXEL_FONT_5X7[' '];
    for (let r = 0; r < 7; r += 1) {
      const bits = bmp[r] || 0;
      for (let c = 0; c < 5; c += 1) {
        if ((bits >> (4 - c)) & 1) {
          rects.push(`<rect x="${(cx + c) * cellPx}" y="${r * cellPx}" width="${Math.max(1, cellPx - 1)}" height="${Math.max(1, cellPx - 1)}" fill="${color}"/>`);
        }
      }
    }
    cx += 6;
  }
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="${escapeHtml(text)}">${rects.join('')}</svg>`;
}

export function escapeHtml(val) {
  if (val === null || val === undefined) return '';
  return String(val)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function num(val, fallback = 0) {
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

export function clamp(v, minV, maxV) {
  return Math.max(minV, Math.min(maxV, v));
}

export function formatTime(isoStr) {
  if (!isoStr) return '--:--:--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr).slice(11, 19) || '--:--:--';
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
}

export function formatShortTime(isoStr) {
  if (!isoStr) return '--:--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr).slice(11, 16) || '--:--';
  return [d.getHours(), d.getMinutes()].map((n) => String(n).padStart(2, '0')).join(':');
}

export function formatDateTime(isoStr) {
  if (!isoStr) return '--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${formatTime(isoStr)}`;
}

export function formatDuration(minutes) {
  const m = Math.max(0, Math.round(num(minutes, 0)));
  if (m === 0) return '0m';
  const h = Math.floor(m / 60);
  const r = m % 60;
  if (h === 0) return `${r}m`;
  if (r === 0) return `${h}h`;
  return `${h}h ${r}m`;
}

export function parsePlateDisplay(rawName) {
  const full = String(rawName || '').trim();
  if (!full) return { display: '', full: '' };
  const base = full.replace(/\\/g, '/').split('/').pop() || full;
  const display = base
    .replace(/\.3mf$/i, '')
    .replace(/\.gcode$/i, '')
    .replace(/_SLICED$/i, '');
  return { display, full };
}

export function parseHoldTitle(rawTitle) {
  const text = String(rawTitle || '').trim();
  const match = text.match(/^(?:\[HOLD\]|【HOLD】|\[暫緩\]|\[暂缓\])\s*(.*)$/i);
  if (!match) return { isHold: false, cleanTitle: text };
  return { isHold: true, cleanTitle: match[1] || text };
}

export function dedupeSubtype(material, subtype) {
  const mat = String(material || '').trim();
  const sub = String(subtype || '').trim();
  if (!sub) return '';
  if (sub.toLowerCase() === mat.toLowerCase()) return '';
  return sub;
}

export function shouldShowChamber(chamberTemp) {
  const t = Number(chamberTemp);
  return Number.isFinite(t) && t > 10;
}

export function sb(text, cls = 'sb-outline') {
  return `<span class="sb ${cls}">${escapeHtml(text)}</span>`;
}

export function printerStateSb(stateCode) {
  const s = String(stateCode || 'IDLE').toUpperCase();
  if (s === 'PRINTING') return sb('列印中', 'sb-green');
  if (s === 'WAIT_PLATE_SWAP') return sb('待換盤', 'sb-amber');
  if (s === 'PAUSED') return sb('暫停', 'sb-soft-amber');
  if (s === 'FAILED') return sb('故障', 'sb-red');
  if (s === 'MAINTENANCE') return sb('維護', 'sb-magenta');
  if (s === 'OFFLINE') return sb('離線', 'sb-soft-red');
  return sb('待命', 'sb-soft-cobalt');
}

export function plateStatusSb(plate) {
  const p = String(plate || 'CLEAR').toUpperCase();
  if (p === 'NEEDS_SWAP') return sb('熱床待換盤', 'sb-amber');
  if (p === 'OCCUPIED') return sb('熱床佔用', 'sb-soft-cobalt');
  return sb('熱床已清檯', 'sb-soft-green');
}

export function jobPrioritySb(prio) {
  const p = String(prio || 'normal').toLowerCase();
  if (p === 'urgent') return sb('緊急', 'sb-red');
  if (p === 'high') return sb('高', 'sb-amber');
  if (p === 'low') return sb('低', 'sb-outline');
  return sb('一般', 'sb-soft-cobalt');
}

export function jobStatusSb(st) {
  const s = String(st || 'queued').toLowerCase();
  if (s === 'printing') return sb('列印中', 'sb-green');
  if (s === 'succeeded') return sb('已完成', 'sb-soft-green');
  if (s === 'rework_required') return sb('需返工', 'sb-red');
  if (s === 'cancelled') return sb('已取消', 'sb-outline');
  return sb('排隊中', 'sb-soft-cobalt');
}
