#!/usr/bin/env node
// Node 22+ ESM CLI helper for operating Google Colab via web-access CDP Proxy (http://localhost:3456).
// Zero external npm dependencies.

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';

const PROXY_URL = (process.env.CDP_PROXY_URL || 'http://localhost:3456').replace(/\/+$/, '');

function printHelp() {
  console.log(`Usage: node colab_cdp_helper.mjs <command> [options]

Commands:
  status                              Check CDP Proxy health and list Colab tabs
  open-colab [--url URL] [--new-blank]
                                      Open Colab in a new background tab and check auth/CAPTCHA state
  upload-nb --file PATH [--target ID] Upload a local .ipynb file via Colab upload input (/setFiles)
  read-outputs --target ID [--cell N] [--json]
                                      Inspect cell execution states, outputs, and auth/CAPTCHA modals
  screenshot --target ID --out PATH [--format png|jpeg]
                                      Capture tab screenshot to local file

Environment:
  CDP_PROXY_URL                       Override proxy base URL (default: http://localhost:3456)`);
}

function parseFlags(argv) {
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) continue;
    const eq = arg.indexOf('=');
    if (eq !== -1) {
      flags[arg.slice(2, eq)] = arg.slice(eq + 1);
    } else if (i + 1 < argv.length && !argv[i + 1].startsWith('--')) {
      flags[arg.slice(2)] = argv[++i];
    } else {
      flags[arg.slice(2)] = true;
    }
  }
  return flags;
}

async function request(pathname, { method = 'GET', body = undefined, headers = {} } = {}) {
  const res = await fetch(`${PROXY_URL}${pathname}`, { method, body, headers });
  const text = await res.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    const msg = data?.error || text || `HTTP ${res.status}`;
    throw new Error(`${method} ${pathname} failed (${res.status}): ${msg}`);
  }
  return data;
}

async function evalTab(targetId, expression) {
  const res = await request(`/eval?target=${encodeURIComponent(targetId)}`, {
    method: 'POST',
    body: expression,
  });
  if (res.error) throw new Error(`eval error: ${res.error}`);
  return res.value;
}

async function cmdStatus(flags) {
  const health = await request('/health');
  let targets = [];
  if (health.connected) {
    targets = await request('/targets');
  }
  const colabTabs = targets
    .filter((t) => (t.url || '').includes('colab.research.google.com'))
    .map((t) => ({ targetId: t.targetId, title: t.title, url: t.url }));

  const out = {
    proxy: PROXY_URL,
    health,
    totalTabs: targets.length,
    colabTabs,
  };
  if (flags.json) {
    console.log(JSON.stringify(out, null, 2));
  } else {
    console.log(`Proxy: ${PROXY_URL} | connected=${health.connected} | browser=${health.browser?.id || 'none'}`);
    console.log(`Open tabs: ${targets.length} | Colab tabs: ${colabTabs.length}`);
    for (const tab of colabTabs) {
      console.log(`  - [${tab.targetId}] ${tab.title} (${tab.url})`);
    }
  }
}

const GATE_DETECT_JS = `(() => {
  const txt = (document.body?.innerText || '').slice(0, 4000);
  const hasCaptcha = /recaptcha|not a robot|還在使用電腦|不是機器人/i.test(txt) ||
    Boolean(document.querySelector('iframe[src*="recaptcha"], .g-recaptcha'));
  const needsLogin = /accounts\\.google\\.com/.test(location.href) ||
    /sign in|登入/i.test(document.title);
  return { title: document.title, url: location.href, hasCaptcha, needsLogin };
})()`;

async function cmdOpenColab(flags) {
  const targetUrl = flags['new-blank']
    ? 'https://colab.research.google.com/#create=true'
    : (typeof flags.url === 'string' ? flags.url : 'https://colab.research.google.com/');
  const created = await request('/new', { method: 'POST', body: targetUrl });
  const targetId = created.targetId;
  const gate = await evalTab(targetId, GATE_DETECT_JS);
  console.log(JSON.stringify({ targetId, ...gate }, null, 2));
}

async function findColabTarget(explicitTarget) {
  if (explicitTarget) return explicitTarget;
  const targets = await request('/targets');
  const colab = targets.find((t) => (t.url || '').includes('colab.research.google.com'));
  if (!colab) throw new Error('No Colab tab found; pass --target ID or run open-colab first.');
  return colab.targetId;
}

async function cmdUploadNb(flags) {
  if (typeof flags.file !== 'string' || !flags.file) {
    throw new Error('--file <path.ipynb> is required');
  }
  const absFile = path.resolve(flags.file);
  if (!fs.existsSync(absFile)) {
    throw new Error(`Notebook file not found: ${absFile}`);
  }
  const targetId = await findColabTarget(typeof flags.target === 'string' ? flags.target : null);

  // Trigger Colab File -> Upload notebook if no file input is already mounted.
  const ensureInputJs = `(() => {
    const existing = document.querySelector('input[type="file"]');
    if (existing) return { ready: true, found: 'direct' };
    const fileBtn = document.querySelector('#file-menu-button, [command="open-upload-notebook"]');
    if (fileBtn) fileBtn.click();
    return { ready: false, clickedMenu: Boolean(fileBtn) };
  })()`;
  const probe = await evalTab(targetId, ensureInputJs);
  if (!probe.ready) {
    await new Promise((r) => setTimeout(r, 700));
    await evalTab(targetId, `(() => {
      const items = [...document.querySelectorAll('div[role="menuitem"], paper-item, mwc-list-item, md-menu-item')];
      const up = items.find((el) => /upload notebook|上傳筆記本/i.test(el.textContent || ''));
      if (up) up.click();
      return Boolean(up);
    })()`);
    await new Promise((r) => setTimeout(r, 900));
    await evalTab(targetId, `(() => {
      const tabs = [...document.querySelectorAll('[role="tab"], paper-tab, md-primary-tab')];
      const tab = tabs.find((el) => /upload|上傳/i.test(el.textContent || ''));
      if (tab) tab.click();
      return Boolean(tab);
    })()`);
    await new Promise((r) => setTimeout(r, 500));
  }

  const setRes = await request(`/setFiles?target=${encodeURIComponent(targetId)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ selector: 'input[type="file"]', files: [absFile] }),
  });

  // Ensure change event fires in case Polymer/Lit listeners expect it.
  await evalTab(targetId, `(() => {
    const inp = document.querySelector('input[type="file"]');
    if (!inp) return false;
    inp.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);

  console.log(JSON.stringify({ targetId, uploaded: absFile, setFiles: setRes }, null, 2));
}

async function cmdReadOutputs(flags) {
  const targetId = await findColabTarget(typeof flags.target === 'string' ? flags.target : null);
  const cellIndex = typeof flags.cell === 'string' ? parseInt(flags.cell, 10) : null;

  const inspectJs = `(() => {
    const cells = [...document.querySelectorAll('div.cell')];
    const readText = (root) => {
      if (!root) return '';
      let out = root.innerText || '';
      for (const el of root.querySelectorAll('*')) {
        if (el.shadowRoot) out += '\\n' + readText(el.shadowRoot);
      }
      return out.trim();
    };
    const items = cells.map((cell, idx) => {
      const running = cell.classList.contains('running') || Boolean(cell.querySelector('.running, colab-run-button[running]'));
      const queued = cell.classList.contains('queued');
      const errorEl = cell.querySelector('.output_error, .traceback');
      const outputArea = cell.querySelector('.output_area, .outputs, colab-output-area');
      const raw = readText(outputArea);
      return {
        index: idx,
        running,
        queued,
        hasError: Boolean(errorEl),
        output: raw.slice(-3000),
      };
    });
    const txt = (document.body?.innerText || '').slice(0, 4000);
    const hasCaptcha = /recaptcha|not a robot|還在使用電腦|不是機器人/i.test(txt) ||
      Boolean(document.querySelector('iframe[src*="recaptcha"], .g-recaptcha'));
    return {
      title: document.title,
      url: location.href,
      hasCaptcha,
      cellCount: items.length,
      cells: ${Number.isInteger(cellIndex) ? `items.filter(c => c.index === ${cellIndex})` : 'items'},
    };
  })()`;

  const result = await evalTab(targetId, inspectJs);
  if (flags.json) {
    console.log(JSON.stringify(result, null, 2));
  } else {
    console.log(`Tab [${targetId}] ${result.title} | cells=${result.cellCount} | captcha=${result.hasCaptcha}`);
    for (const c of result.cells) {
      const state = c.running ? 'RUNNING' : (c.queued ? 'QUEUED' : (c.hasError ? 'ERROR' : 'IDLE'));
      console.log(`--- Cell ${c.index} [${state}] ---`);
      if (c.output) console.log(c.output);
    }
  }
}

async function cmdScreenshot(flags) {
  if (typeof flags.out !== 'string' || !flags.out) {
    throw new Error('--out <path.png> is required');
  }
  const targetId = await findColabTarget(typeof flags.target === 'string' ? flags.target : null);
  const absOut = path.resolve(flags.out);
  fs.mkdirSync(path.dirname(absOut), { recursive: true });
  const format = flags.format === 'jpeg' ? 'jpeg' : 'png';
  const res = await request(
    `/screenshot?target=${encodeURIComponent(targetId)}&file=${encodeURIComponent(absOut)}&format=${format}`
  );
  if (!fs.existsSync(absOut)) {
    throw new Error(`Screenshot did not produce file: ${absOut}`);
  }
  console.log(JSON.stringify({ targetId, ...res, bytes: fs.statSync(absOut).size }, null, 2));
}

async function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  if (!cmd || cmd === '--help' || cmd === '-h') {
    printHelp();
    return;
  }
  const flags = parseFlags(rest);
  if (cmd === 'status') await cmdStatus(flags);
  else if (cmd === 'open-colab') await cmdOpenColab(flags);
  else if (cmd === 'upload-nb') await cmdUploadNb(flags);
  else if (cmd === 'read-outputs') await cmdReadOutputs(flags);
  else if (cmd === 'screenshot') await cmdScreenshot(flags);
  else {
    console.error(`Unknown subcommand: ${cmd}`);
    printHelp();
    process.exitCode = 1;
  }
}

main().catch((err) => {
  console.error(err.message || err);
  process.exit(1);
});
