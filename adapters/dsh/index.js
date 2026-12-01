/**
 * @chipspark/dsh-plugin-session-digest — DSH 适配器入口（ESM）。
 *
 * 薄壳边界：
 *   读 DSH 会话（只读）→ 归一化成 transcript 契约 → 调 Python core → 落 digest.json。
 *   所有策略（窗口、去重、归档顺序、提示词、截断）都在 core/digest_core，这里不复制。
 *
 * 触发面（能力矩阵见 docs/ADAPTERS.md）：
 *   - 命令 `/session-digest view|history|now|help`（与 Hermes 同文案）
 *   - `agent/turn-stopping` 事件（DSH 的「每轮结束」对应物），后台线程跑、不阻塞收尾
 *   - 宿主中立调度：`adapters/dsh/bin/digest-once.mjs`，由 OS/WSL cron 调用
 *
 * 显式不做：
 *   - 不注册 tools（命令 + 文件契约已够；少一个工具面就少一份 schema 负担）
 *   - 不往 system prompt 注入摘要（消费方是文件读者，不是本插件）
 *   - 不用 DSH `schedule_*` 做定时（它是 prompt 投递，会花 token；规范 §12.11）
 */

import { fileURLToPath } from 'node:url';
import path from 'node:path';

import { resolveConfig } from './lib/config.js';
import { renderHistory, renderView, runDigest } from './lib/digest-run.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));

export const name = 'session-digest';
export const inject = ['commands', 'llm'];

const HELP = `跨会话摘要
/session-digest view [N]   查看当前摘要全文（只读，不重跑）
/session-digest history [N] 查看 rollover 历史摘要（默认 10 条）
/session-digest now        立即重新生成摘要（会覆盖 digest.json）
/session-digest help       本说明`;

export function apply(ctx, config = {}) {
  const cfg = resolveConfig(config);
  const log = (...parts) => {
    // 不依赖宿主 logger：写到 stdout 让宿主自己收；失败也不影响功能
    try {
      // eslint-disable-next-line no-console
      console.log('[session-digest]', ...parts);
    } catch {
      /* 忽略 */
    }
  };

  if (!cfg.enabled) {
    log('disabled by config');
    return;
  }

  // ---- 命令面（与 Hermes 同文案）----
  ctx.commands.register({
    name: 'session-digest',
    description: '跨会话摘要：view/history/now/help',
    input: { hint: '<view|history|now|help>' },
    handler: async ({ rawInput, signal }) => {
      const arg = String(rawInput || '').trim();
      const [subPart, ...restParts] = arg.split(/\s+/);
      const sub = (subPart || '').toLowerCase();
      const rest = restParts.join(' ');
      try {
        if (['view', 'show', 'current', 'cat'].includes(sub)) {
          return { kind: 'success', text: renderView(cfg) };
        }
        if (['history', 'hist', 'log'].includes(sub)) {
          return { kind: 'success', text: renderHistory(cfg, rest.trim() || 10) };
        }
        if (['', 'now', 'run'].includes(sub)) {
          const result = await runDigest(ctx, { ...cfg, debounceMinutes: 0 });
          if (result.reason === 'no-sessions') {
            return { kind: 'success', text: '窗口内没有可摘要的会话（digest.json 未改动）。' };
          }
          if (!result.ok) {
            return { kind: 'error', text: `摘要失败：${result.reason || 'unknown'}` };
          }
          const d = result.data || {};
          return {
            kind: 'success',
            text:
              `最近 ${d.window_hours}h：${d.summary || '无明显动向'}\n` +
              `项目：${(d.projects || []).join(', ') || '—'}`,
          };
        }
        if (['help', '?'].includes(sub)) return { kind: 'success', text: HELP };
        return { kind: 'error', text: `未知子命令：${sub}\n\n${HELP}` };
      } catch (e) {
        log('command failed', String(e && e.message ? e.message : e));
        return { kind: 'error', text: `摘要失败：${String(e && e.message ? e.message : e)}` };
      } finally {
        void signal;
      }
    },
  });

  // ---- 每轮结束触发（后台跑，不阻塞 turn 收尾）----
  if (cfg.trigger === 'turn-end') {
    let lastAttempt = 0;
    const gapMs = Math.max(0, Number(cfg.debounceMinutes) || 0) * 60 * 1000;
    ctx.on('agent/turn-stopping', () => {
      const now = Date.now();
      if (now - lastAttempt < gapMs) return; // 便宜的进程内闸，core 还会再闸一次
      lastAttempt = now;
      queueMicrotask(() => {
        runDigest(ctx, cfg, 'turn-end')
          .then((result) => {
            if (!result.ok && result.reason !== 'no-sessions' && result.reason !== 'debounced') {
              log('turn-end digest not ok:', result.reason, result.detail ? String(result.detail) : '');
            }
          })
          .catch((e) => log('turn-end crash', String(e && e.message ? e.message : e)));
      });
    });
  }

  log(
    `mounted home=${cfg.home} sessions=${cfg.sessionsRoot} python=${cfg.python} trigger=${cfg.trigger}`
  );
}

export default { name, inject, apply };
export { HERE as packageDir };
