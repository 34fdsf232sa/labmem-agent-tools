import { spawn } from "node:child_process";

export const DEFAULT_PYTHON = process.env.LABMEM_PRINT_OPS_PYTHON || "python";
export const DEFAULT_SCRIPT = process.env.LABMEM_PRINT_OPS_SCRIPT || "";
export const DEFAULT_CONFIG = process.env.LABMEM_PRINT_OPS_CONFIG || "";
export const DEFAULT_GROUP = process.env.LABMEM_PRINT_OPS_GROUP_CHAT_ID || "";
export const DEFAULT_DASHBOARD_URL = process.env.LABMEM_PRINT_OPS_DASHBOARD_URL || "http://127.0.0.1:18792";

export const SUPPORTED_CB_ACTIONS = new Set([
  "plate_swapped",
  "start_job",
  "mark_success",
  "mark_rework",
  "ack_ticket",
  "resolve_ticket",
]);

export function resolveConfig(value = {}) {
  return {
    enabled: value.enabled !== false,
    pythonPath: value.pythonPath || DEFAULT_PYTHON,
    scriptPath: value.scriptPath || DEFAULT_SCRIPT,
    configPath: value.configPath || DEFAULT_CONFIG,
    groupChatId: value.groupChatId || DEFAULT_GROUP,
    dashboardUrl: value.dashboardUrl || DEFAULT_DASHBOARD_URL,
    timeoutMs: Number(value.timeoutMs) || 30000,
  };
}

export function runCli(config, args) {
  if (!config?.scriptPath || !config?.configPath) {
    return Promise.reject(new Error("Missing scriptPath or configPath in labmem-print-ops plugin config"));
  }
  return new Promise((resolve, reject) => {
    const cliArgs = [config.scriptPath, "--config", config.configPath, "--json", ...args];
    const child = spawn(config.pythonPath || DEFAULT_PYTHON, cliArgs, {
      windowsHide: true,
      shell: false,
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error("print-ops command timed out"));
    }, config.timeoutMs);
    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
      if (stdout.length > 512_000) child.kill();
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
      if (stderr.length > 64_000) child.kill();
    });
    child.on("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      if (code !== 0) {
        let message = stderr.trim() || stdout.trim() || `print_ops exited ${code}`;
        try {
          message = JSON.parse(message).error || message;
        } catch {}
        reject(new Error(message));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch {
        reject(new Error("print_ops returned invalid JSON"));
      }
    });
  });
}

function parseTokens(raw) {
  const tokens = [];
  const re = /"([^"]*)"|'([^']*)'|(\S+)/g;
  let m;
  while ((m = re.exec(String(raw || ""))) !== null) {
    tokens.push(m[1] ?? m[2] ?? m[3]);
  }
  return tokens;
}

export function buildCliArgsFromSlash(rawArgs, senderId) {
  const tokens = parseTokens(rawArgs);
  const sub = (tokens[0] || "status").toLowerCase();
  const actor = String(senderId || "").trim();

  if (sub === "status" || sub === "fleet") {
    return { mode: "fleet", cliArgs: ["fleet", "status"] };
  }
  if (sub === "queue" || sub === "jobs") {
    const pid = tokens[1];
    const args = ["job", "list"];
    if (pid) args.push("--printer-id", pid);
    return { mode: "queue", cliArgs: args };
  }
  if (sub === "filament" || sub === "spools") {
    return { mode: "filament", cliArgs: ["spool", "list"] };
  }
  if (sub === "set-filament" || sub === "material") {
    const printerId = tokens[1];
    const material = tokens[2];
    const subtype = tokens.slice(3).join(" ");
    if (!printerId || !material) {
      throw new Error("用法：/print set-filament <P1S|H2S|A1> <材料如 ABS/PETG-HF> [型号]");
    }
    const args = ["printer", "set-filament", printerId, "--material", material, "--actor-feishu-id", actor];
    if (subtype) args.push("--subtype", subtype);
    return { mode: "set-filament", cliArgs: args };
  }
  if (sub === "swap") {
    const printerId = tokens[1];
    const note = tokens.slice(2).join(" ") || "飞书群内确认换盘清台";
    if (!printerId) throw new Error("用法：/print swap <P1S|H2S|A1> [备注]");
    return {
      mode: "swap",
      cliArgs: ["printer", "plate", "--printer-id", printerId, "--plate-status", "CLEAR", "--note", note, "--actor-feishu-id", actor],
    };
  }
  if (sub === "pass" || sub === "ok") {
    const jobId = tokens[1];
    const grams = tokens[2];
    if (!jobId) throw new Error("用法：/print pass <JOB-ID> [实际克重]");
    const args = ["job", "status", jobId, "--status", "succeeded", "--actor-feishu-id", actor];
    if (grams && !Number.isNaN(Number(grams))) args.push("--actual-grams", grams);
    return { mode: "pass", cliArgs: args };
  }
  if (sub === "rework") {
    const jobId = tokens[1];
    const reason = tokens[2] || "other";
    const note = tokens.slice(3).join(" ");
    if (!jobId) throw new Error("用法：/print rework <JOB-ID> [原因枚举] [说明]");
    const args = ["job", "status", jobId, "--status", "rework_required", "--rework-reason", reason, "--actor-feishu-id", actor];
    if (note) args.push("--qa-note", note);
    return { mode: "rework", cliArgs: args };
  }
  if (sub === "ticket") {
    const title = tokens.slice(1).join(" ").trim();
    if (!title) throw new Error("用法：/print ticket <工单标题>");
    return {
      mode: "ticket",
      cliArgs: ["ticket", "create", "--title", title, "--severity", "warn", "--actor-feishu-id", actor],
    };
  }
  if (sub === "roles" || sub === "members") {
    return { mode: "roles", cliArgs: ["member", "list"] };
  }
  if (sub === "ui" || sub === "help") {
    return { mode: sub, cliArgs: [] };
  }
  throw new Error(`未知子命令：${sub}。支持：status / queue / filament / set-filament / swap / pass / rework / ticket / roles / ui`);
}

export function formatSlashReply(mode, data, config) {
  if (mode === "ui") return `3D 打印控制台地址：${config.dashboardUrl}`;
  if (mode === "help") {
    return [
      "LabMem 3D 打印管理指令：",
      "- /print status — 查看 P1S/H2S/A1 实时状态与当前耗材",
      "- /print queue [机台] — 查看排单队列",
      "- /print filament — 查看多材料耗材库余量",
      "- /print set-filament <机台> <材料> [型号] — 切换机台当前耗材（队长/机械）",
      "- /print swap <机台> [备注] — 换盘员/机械确认清台换盘",
      "- /print pass <JOB-ID> [克重] — 标记打印成功",
      "- /print rework <JOB-ID> [原因] [说明] — 标记需返工并通知组长",
      "- /print ticket <标题> — 发起协同工单（换盘员自动发送给队长与机械组长）",
      `- 控制台：${config.dashboardUrl}`,
    ].join("\n");
  }
  if (mode === "fleet") {
    const lines = ["【3D 打印机实时总览】"];
    for (const p of data.printers || []) {
      const tel = p.telemetry || {};
      const pct = tel.progress_pct ?? tel.mc_percent ?? 0;
      const mat = p.active_material || p.default_material || "--";
      lines.push(`- ${p.printer_id} [${p.state} / 热床:${p.plate_status}] 耗材:${mat} 进度:${pct}%`);
    }
    lines.push(`排队:${data.queued_jobs_count || 0} | 打印中:${data.active_jobs_count || 0} | 待办工单:${data.open_work_orders_count || 0} | 低料预警:${data.low_spools_count || 0}`);
    lines.push(`看板：${config.dashboardUrl}`);
    return lines.join("\n");
  }
  if (mode === "queue") {
    const list = (Array.isArray(data) ? data : []).filter((j) => j.status === "queued" || j.status === "printing");
    if (!list.length) return "当前排单队列为空。";
    return ["【排单队列】", ...list.slice(0, 12).map((j) => `- ${j.job_id} [${j.printer_id}/${j.status}] #${j.queue_order} ${j.title} (${j.material_type}${j.material_mismatch_warning ? " 需换料" : ""})`)].join("\n");
  }
  if (mode === "filament") {
    const spools = data.spools || [];
    if (!spools.length) return "耗材库为空。";
    return ["【耗材库存】", ...spools.slice(0, 15).map((s) => `- ${s.spool_id} ${s.material_type}: ${Math.round(s.remaining_grams)}g [${s.mounted_printer_id || s.status}]`)].join("\n");
  }
  if (mode === "set-filament") {
    return `已将 ${data.printer_id} 当前耗材切换为 ${data.active_material} ${data.active_filament_subtype || ""}`.trim();
  }
  if (mode === "swap") {
    return `${data.printer?.printer_id} 热床状态已更新为 ${data.printer?.plate_status} (${data.printer?.state})`;
  }
  if (mode === "pass") {
    return `任务 ${data.job?.job_id} 已标记打印成功（状态：${data.job?.status}）。`;
  }
  if (mode === "rework") {
    return `任务 ${data.job?.job_id} 已标记返工（次数：${data.job?.rework_count}），已通知队长与机械组长。`;
  }
  if (mode === "ticket") {
    return `工单 ${data.ticket_id} 已发送给 ${(data.to_members || []).map((m) => m.display_name).join("、") || "队长与机械组长"}。`;
  }
  if (mode === "roles") {
    return ["【成员与权限】", ...(Array.isArray(data) ? data : []).map((m) => `- ${m.display_name}: ${(m.roles || []).join(", ")}`)].join("\n");
  }
  return JSON.stringify(data);
}
