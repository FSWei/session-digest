#!/usr/bin/env node
/**
 * probe-dsh-session.mjs — 实测 DSH 会话存储格式（只读，不改任何文件）。
 *
 * 这是本仓库「DSH 会话 schema」结论的可复现证据：
 *   node tools/probe-dsh-session.mjs
 *
 * 结论（2026-12-01 实测，DSH desktop）：
 *   - 路径 <DSH_HOME>/sessions/<cwd-slug>/<session-id>/session.v4.jsonl.zstd
 *   - 文件是「多帧 zstd 拼接」：1 个头部帧 + 每个 durable append 批一个帧
 *     （@deepseek-ai/dsh-session-persistence-jsonl README「Physical encoding」）
 *   - 单次 zstdDecompressSync 只能解第一帧 → 必须用 lib/zstd-frames.js 切帧
 *   - 每行一个事件：{type, seq, time, data}
 *   - 用户文本在 type="user/message" 的 data.content[].text（block 数组）
 *   - 标题在 type="session/title" 的 data.title
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';

import { splitFrames } from '../adapters/dsh/lib/zstd-frames.js';
import { decodeSessionFile, parseEvents } from '../adapters/dsh/lib/dsh-sessions.js';

const ROOT = process.argv[2] || process.env.SESSION_DIGEST_DSH_SESSIONS
  || path.join(process.env.DSH_HOME || path.join(os.homedir(), 'dsh'), 'sessions');

function walk(root, depth, out) {
  let entries;
  try {
    entries = fs.readdirSync(root, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const e of entries) {
    const p = path.join(root, e.name);
    if (e.isDirectory()) {
      if (depth > 0) walk(p, depth - 1, out);
    } else if (/^session(\.v\d+)?\.jsonl(\.zstd)?$/.test(e.name)) {
      out.push(p);
    }
  }
  return out;
}

function main() {
  console.log('node            :', process.version);
  console.log('builtin zstd    :', typeof zlib.zstdDecompressSync === 'function');
  console.log('sessions root   :', ROOT);
  if (!fs.existsSync(ROOT)) {
    console.error('FAIL: sessions root 不存在');
    process.exit(2);
  }
  const files = walk(ROOT, 2, []);
  console.log('session files   :', files.length);

  // 挑事件行最多的那个会话做 schema 样本
  let best = null;
  for (const file of files) {
    let text;
    try {
      text = decodeSessionFile(file, []);
    } catch {
      continue;
    }
    const lines = text.split('\n').filter((l) => l.trim()).length;
    if (!best || lines > best.lines) best = { file, lines, text };
  }
  if (!best) {
    console.error('FAIL: 没有可解码的会话文件');
    process.exit(1);
  }
  const buf = fs.readFileSync(best.file);
  console.log('sample file     :', best.file);
  console.log('compressed bytes:', buf.length);
  const frames = splitFrames(buf);
  console.log('zstd frames     :', frames.length, '(single-shot decode would yield',
    zlib.zstdDecompressSync(buf).length, 'bytes only)');
  console.log('decoded bytes   :', Buffer.byteLength(best.text, 'utf8'));
  console.log('event lines     :', best.lines);

  const counts = new Map();
  for (const line of best.text.split('\n')) {
    if (!line.trim()) continue;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      continue;
    }
    counts.set(event.type, (counts.get(event.type) || 0) + 1);
  }
  console.log('\n--- event type -> count ---');
  for (const [type, count] of [...counts.entries()].sort((a, b) => b[1] - a[1])) {
    console.log(String(count).padStart(5), type);
  }

  const parsed = parseEvents(best.text);
  console.log('\n--- parseEvents() ---');
  console.log('header   :', JSON.stringify(parsed.header));
  console.log('title    :', JSON.stringify(parsed.title));
  console.log('userTexts:', parsed.userTexts.length, 'first =',
    JSON.stringify((parsed.userTexts[0] || '').slice(0, 120)));
  console.log('lastTime :', parsed.lastTime, '(ms epoch)');
}

main();
