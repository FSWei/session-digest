#!/usr/bin/env node
/**
 * digest-once.mjs — 宿主中立的一次性入口（给 OS / WSL cron 用）。
 *
 * 为什么需要它：DSH 的 `schedule_*` 是「向会话投递 prompt」的 agent 任务，会花
 * token 且要求 Host 在跑；不能当 cron 用（规范 §12.11）。所以定时这件事交给
 * 操作系统的调度器，本脚本只保证「跑一次、单写者、失败退出非 0」。
 *
 * 注意：没有宿主进程就拿不到 ctx.llm，因此本入口走**外部 OpenAI 兼容 API**。
 * 该路径**未经真实端点验证**，密钥只从环境变量读：
 *   SESSION_DIGEST_LLM_API_KEY / OPENAI_API_KEY（必填）
 *   SESSION_DIGEST_LLM_BASE_URL / SESSION_DIGEST_LLM_MODEL（可选）
 *
 * 用法：
 *   node bin/digest-once.mjs --home D:/dsh/session-digest --reason cron
 *   node bin/digest-once.mjs --sessions-root D:/dsh/sessions --print-transcript
 *
 * 退出码：0 成功或无事可做（no-sessions/debounced）；1 失败；2 参数错误。
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import * as bridge from '../lib/core-bridge.js';
import { ensureDirs, readWindowHours, resolveConfig } from '../lib/config.js';
import { readTranscript } from '../lib/dsh-sessions.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = { reason: 'cron', llmCommand: '', printTranscript: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--home') out.home = argv[++i];
    else if (arg === '--sessions-root') out.sessionsRoot = argv[++i];
    else if (arg === '--reason') out.reason = argv[++i];
    else if (arg === '--llm-cmd') out.llmCommand = argv[++i];
    else if (arg === '--print-transcript') out.printTranscript = true;
    else if (arg === '--help' || arg === '-h') out.help = true;
    else throw new Error(`未知参数: ${arg}`);
  }
  return out;
}

async function main() {
  let args;
  try {
    args = parseArgs(process.argv.slice(2));
  } catch (e) {
    console.error(String(e.message));
    return 2;
  }
  if (args.help) {
    console.log(
      'digest-once.mjs [--home DIR] [--sessions-root DIR] [--reason R] [--llm-cmd CMD] [--print-transcript]'
    );
    return 0;
  }
  const cfg = resolveConfig({ home: args.home, sessionsRoot: args.sessionsRoot });
  ensureDirs(cfg);

  const transcript = readTranscript({
    root: cfg.sessionsRoot,
    windowHours: readWindowHours(cfg),
    includeSubagents: cfg.includeSubagents,
  });
  if (args.printTranscript) {
    console.log(JSON.stringify(transcript, null, 2));
  }
  if (transcript.warnings.length) {
    console.error(`[session-digest] warnings=${transcript.warnings.length}: ${transcript.warnings.slice(0, 3).join(' | ')}`);
  }
  if (!transcript.sessions.length) {
    console.log(JSON.stringify({ ok: true, reason: 'no-sessions' }));
    return 0;
  }
  if (!process.env.SESSION_DIGEST_LLM_API_KEY && !process.env.OPENAI_API_KEY && !args.llmCommand) {
    console.error(
      '[session-digest] 缺少外部 LLM 配置：设置 SESSION_DIGEST_LLM_API_KEY（或 OPENAI_API_KEY），' +
        '或用 --llm-cmd 指定一个「读 stdin JSON、写 stdout 文本」的命令。' +
        '宿主内路径请用 /session-digest now（那条走 ctx.llm，不需要 key）。'
    );
    return 1;
  }

  const transcriptPath = bridge.writeTempJson(
    cfg.home,
    'cron-transcript',
    { ...transcript, warnings: undefined }
  );
  try {
    const result = bridge.runOnce(cfg, transcriptPath, args.reason);
    console.log(JSON.stringify(result));
    return result.ok || result.reason === 'no-sessions' || result.reason === 'debounced' ? 0 : 1;
  } finally {
    bridge.cleanup([transcriptPath]);
  }
}

main().then(
  (code) => process.exit(code),
  (e) => {
    console.error('[session-digest] crash:', e && e.stack ? e.stack : String(e));
    process.exit(1);
  }
);
