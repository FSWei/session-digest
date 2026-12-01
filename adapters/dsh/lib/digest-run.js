/**
 * digest-run.js — DSH 侧一轮摘要的编排（ESM）。
 *
 * 这个文件里**没有策略**：窗口、条数、去重、归档顺序、提示词、截断全部在 core。
 * 它只做四件事：
 *   1. 读 DSH 会话 → transcript 契约
 *   2. 调 core 的 prepare（顺带 claim 去抖，省一次 LLM 花费）
 *   3. 用宿主原生 ctx.llm 跑请求（第一次失败才用 retry_messages 再跑一次）
 *   4. 调 core 的 finish 落盘
 */

import path from 'node:path';

import * as bridge from './core-bridge.js';
import { ensureDirs, readWindowHours } from './config.js';
import { readTranscript } from './dsh-sessions.js';
import { complete } from './llm.js';

/**
 * 跑一轮。永不抛异常——调用方是命令/钩子，摘要失败不能影响用户。
 * @returns {Promise<{ok: boolean, reason?: string, data?: object, detail?: any}>}
 */
export async function runDigest(ctx, cfg, reason = 'turn-end') {
  const temps = [];
  try {
    if (!cfg.enabled) return { ok: false, reason: 'disabled' };
    ensureDirs(cfg);
    const windowHours = readWindowHours(cfg);
    const transcript = readTranscript({
      root: cfg.sessionsRoot,
      windowHours,
      includeSubagents: cfg.includeSubagents,
    });
    const transcriptPath = bridge.writeTempJson(cfg.home, 'transcript', transcript);
    temps.push(transcriptPath);

    const plan = bridge.prepare(cfg, transcriptPath, reason, cfg.debounceMinutes);
    if (!plan.ok) return plan;
    if (plan.reason === 'no-sessions') return { ok: true, reason: 'no-sessions' };

    const planPath = bridge.writeTempJson(cfg.home, 'plan', plan);
    temps.push(planPath);

    let raw = await complete(ctx, cfg, plan.messages, 0);
    let result = bridge.finish(cfg, planPath, raw);

    // 与 Hermes 一致的两段重试：第一次解析失败才用 retry_messages 再花一次调用
    if (!result.ok && result.reason === 'llm-failed' && Array.isArray(plan.retry_messages)) {
      raw = await complete(ctx, cfg, plan.retry_messages, 1);
      result = bridge.finish(cfg, planPath, raw);
    }
    if (result && result.warnings) delete result.warnings;
    return result;
  } catch (e) {
    return { ok: false, reason: 'error', detail: String(e && e.message ? e.message : e) };
  } finally {
    bridge.cleanup(temps);
  }
}

/** 只读：当前摘要文本（给命令用）。 */
export function renderView(cfg) {
  const result = bridge.view(cfg);
  if (result.json && result.json.ok === false) return '还没有摘要文件（digest.json 不存在）。';
  return result.stdout || result.stderr || '读取失败。';
}

/** 只读：历史归档文本。 */
export function renderHistory(cfg, n = 10) {
  const result = bridge.history(cfg, n);
  return result.stdout || result.stderr || '读取失败。';
}

/** 摘要文件路径（健康检查/排障用）。 */
export function snapshotPath(cfg) {
  return path.join(cfg.home, 'state', 'digest.json');
}
