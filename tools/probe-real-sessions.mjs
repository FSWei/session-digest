#!/usr/bin/env node
/**
 * probe-real-sessions.mjs — 用**真实** DSH 会话存储跑一次只读归一化，看耗时与产出。
 *
 * 只读：不写任何文件、不调 LLM、不碰 DSH 进程。
 *   node tools/probe-real-sessions.mjs [--window 6] [--subagents]
 */

import os from 'node:os';
import path from 'node:path';

import { readTranscript } from '../adapters/dsh/lib/dsh-sessions.js';

const args = process.argv.slice(2);
const getArg = (name, fallback) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : fallback;
};
const windowHours = Number(getArg('--window', 6));
const includeSubagents = args.includes('--subagents');
const root =
  getArg('--root', null) ||
  process.env.SESSION_DIGEST_DSH_SESSIONS ||
  path.join(process.env.DSH_HOME || path.join(os.homedir(), 'dsh'), 'sessions');

console.log('root            :', root);
console.log('windowHours     :', windowHours);
console.log('includeSubagents:', includeSubagents);

const started = Date.now();
const payload = readTranscript({ root, windowHours, includeSubagents });
const elapsed = Date.now() - started;

console.log('elapsed ms      :', elapsed);
console.log('sessions        :', payload.session_count);
console.log('warnings        :', payload.warnings.length);
for (const warning of payload.warnings.slice(0, 5)) console.log('  !', warning);
console.log('\n--- 每个纳入会话（只显示标题与文本条数，不打印内容）---');
for (const s of payload.sessions) {
  const ageMin = Math.round((Date.now() / 1000 - s.last_at) / 60);
  console.log(
    `  ${s.session_id.slice(0, 20).padEnd(22)} texts=${String(s.user_texts.length).padStart(3)} ` +
      `age=${String(ageMin).padStart(5)}min title=${JSON.stringify(s.title.slice(0, 40))}`
  );
}
const totalTexts = payload.sessions.reduce((n, s) => n + s.user_texts.length, 0);
console.log('\ntotal user texts:', totalTexts);
