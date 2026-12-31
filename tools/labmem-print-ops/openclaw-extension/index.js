import { definePluginEntry } from "openclaw/plugin-sdk/core";
import {
  SUPPORTED_CB_ACTIONS,
  buildCliArgsFromSlash,
  formatSlashReply,
  resolveConfig,
  runCli,
} from "./logic.js";

export default definePluginEntry({
  id: "labmem-print-ops",
  name: "LabMem Print Ops",
  description: "Feishu /print bot commands & CardKit 2.0 interactive callbacks.",
  register(api) {
    const config = resolveConfig(api.pluginConfig);
    if (!config.enabled) return;

    api.registerInteractiveHandler({
      channel: "feishu",
      namespace: "labmem-print-ops",
      handler: async (ctx) => {
        const value = ctx.rawEvent?.action?.value || {};
        const action = String(ctx.payload || "").trim().split("/", 1)[0];
        if (config.groupChatId && ctx.conversationId !== config.groupChatId) {
          return { toast: { type: "error", content: "此列印看板僅限在指定群組操作" } };
        }
        if (!ctx.senderId) {
          return { toast: { type: "error", content: "無法辨識操作人的飛書身分" } };
        }
        if (action === "check_connection") {
          api.logger?.info?.("labmem-print-ops Feishu connection check received");
          return { toast: { type: "success", content: "飛書 → Amadeus 回傳正常，未變更任何排單。" } };
        }
        const entityId = String(value.entity_id || "");
        const version = Number(value.entity_version);
        const idempotencyKey = String(value.idempotency_key || "");
        if (!SUPPORTED_CB_ACTIONS.has(action) || !entityId || !Number.isInteger(version) || !idempotencyKey) {
          return { toast: { type: "error", content: "卡片資料不完整或已過期" } };
        }
        try {
          const res = await runCli(config, [
            "callback", "handle",
            "--action", action,
            "--entity-id", entityId,
            "--version", String(version),
            "--idempotency-key", idempotencyKey,
            "--actor-feishu-id", ctx.senderId,
            "--conversation-id", ctx.conversationId || "",
          ]);
          const labels = {
            plate_swapped: "已確認清台換盤",
            start_job: "已登記開始列印",
            mark_success: "已回報完工並記錄耗材",
            mark_rework: "已回報返工並通知組長",
            ack_ticket: "已确认收到工单",
            resolve_ticket: "工单已标记解决",
          };
          return {
            toast: {
              type: "success",
              content: res.duplicate ? `${labels[action]}（已忽略重複操作）` : labels[action],
            },
          };
        } catch (err) {
          api.logger?.warn?.(`labmem-print-ops callback failed: ${String(err)}`);
          return { toast: { type: "error", content: String(err.message || err).slice(0, 120) } };
        }
      },
    });

    api.registerCommand({
      name: "print",
      description: "Query and operate 3D printers, unlocked filaments, dispatch queue, and work orders.",
      acceptsArgs: true,
      handler: async (ctx = {}) => {
        try {
          const rawArgs = ctx.args ?? ctx.rawArgs ?? "";
          const senderId = ctx.senderId || "";
          const { mode, cliArgs } = buildCliArgsFromSlash(rawArgs, senderId);
          if (!cliArgs.length) {
            return { text: formatSlashReply(mode, {}, config) };
          }
          const res = await runCli(config, cliArgs);
          return { text: formatSlashReply(mode, res, config) };
        } catch (err) {
          return { text: `打印指令失败：${String(err.message || err)}` };
        }
      },
    });
  },
});
