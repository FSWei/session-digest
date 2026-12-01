/**
 * dsh-sessions.js — 把 DSH 会话存储读成 transcript 契约（只读，ESM）。
 *
 * 实测事实（2026-12-01，DSH desktop）：
 *   布局 <root>/<cwd-slug>/<encoded-session-id>/session.v4.jsonl.zstd
 *   文件 = 标准多帧 zstd 拼接：1 个头部帧 + 每个 durable append 批一个帧
 *          （@deepseek-ai/dsh-session-persistence-jsonl README「Physical encoding」）
 *   每行一个事件：{type, seq, time, data}
 *
 * 只读。单个会话解码失败只记 warning 并跳过，不把异常抛给调用方。
 */

import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

import { splitFrames } from './zstd-frames.js';

const SESSION_FILE = /^session(\.v(\d+))?\.jsonl(\.zstd)?$/;
const MAX_TEXT = 200; // 与 Hermes 适配器一致：适配器侧先截到 200

export function hasBuiltinZstd() {
  return typeof zlib.zstdDecompressSync === 'function';
}

/** 解压一个会话文件为字符串；支持多帧 zstd 与未压缩 jsonl。 */
export function decodeSessionFile(file, warnings) {
  const buf = fs.readFileSync(file);
  if (!path.basename(file).endsWith('.zstd')) return buf.toString('utf8');
  if (!hasBuiltinZstd()) {
    warnings.push(`zstd-unsupported:${file}`);
    return '';
  }
  const parts = [];
  for (const frame of splitFrames(buf)) {
    if (!frame.ok) {
      // 尾部撕裂帧：保留能解的部分（与后端 crash-recovery 语义一致）
      warnings.push(`torn-frame:${file}@${frame.start}`);
      break;
    }
    try {
      parts.push(zlib.zstdDecompressSync(frame.buf));
    } catch (e) {
      warnings.push(`frame-decode:${file}@${frame.start}:${e.message}`);
      break;
    }
  }
  return Buffer.concat(parts).toString('utf8');
}

/** 选该会话目录里版本最高的真身文件。 */
export function pickSessionFile(dir) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return null;
  }
  let best = null;
  for (const e of entries) {
    if (!e.isFile()) continue;
    const m = SESSION_FILE.exec(e.name);
    if (!m) continue;
    const version = m[2] ? Number(m[2]) : 0;
    const compressed = m[3] ? 1 : 0;
    const score = version * 10 + compressed;
    if (!best || score > best.score) best = { score, version, file: path.join(dir, e.name) };
  }
  return best;
}

/** 从一个事件里抽纯文本（content 是 block 数组）。 */
export function blocksToText(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  const out = [];
  for (const block of content) {
    if (block && block.type === 'text' && typeof block.text === 'string') out.push(block.text);
  }
  return out.join('\n');
}

/** 解析一个会话的事件流。 */
export function parseEvents(text) {
  const result = { header: null, title: '', userTexts: [], lastTime: 0, seqMax: -1 };
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      continue;
    }
    if (event.type === 'session') {
      result.header = event;
      if (typeof event.createdAt === 'number') result.lastTime = Math.max(result.lastTime, event.createdAt);
      continue;
    }
    if (typeof event.seq === 'number') result.seqMax = Math.max(result.seqMax, event.seq);
    if (typeof event.time === 'number') result.lastTime = Math.max(result.lastTime, event.time);
    if (event.type === 'session/title') {
      const t = event.data && event.data.title;
      if (typeof t === 'string' && t.trim()) result.title = t.trim();
    } else if (event.type === 'user/message') {
      const text = blocksToText(event.data && event.data.content).trim();
      if (text.length > 1) result.userTexts.push(text.slice(0, MAX_TEXT));
    }
  }
  return result;
}

/** 遍历 <root>/<slug>/<session>/。 */
export function walkSessionDirs(root) {
  const out = [];
  let slugs;
  try {
    slugs = fs.readdirSync(root, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const slug of slugs) {
    if (!slug.isDirectory()) continue;
    const slugDir = path.join(root, slug.name);
    let sessions;
    try {
      sessions = fs.readdirSync(slugDir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const s of sessions) {
      if (!s.isDirectory()) continue;
      out.push({ slug: slug.name, id: s.name, dir: path.join(slugDir, s.name) });
    }
  }
  return out;
}

/**
 * 读 DSH 会话存储，返回 transcript 契约对象（v1）。
 * @param {object} options
 * @param {string} options.root
 * @param {number} [options.windowHours]
 * @param {boolean} [options.includeSubagents]
 * @param {number} [options.nowMs] 注入当前时间，便于测试
 */
export function readTranscript(options) {
  const root = options.root;
  const windowHours = Number(options.windowHours ?? 6);
  const includeSubagents = options.includeSubagents === true;
  const nowMs = Number(options.nowMs ?? Date.now());
  const cutoffMs = nowMs - windowHours * 3600 * 1000;
  const warnings = [];
  const sessions = [];

  for (const entry of walkSessionDirs(root)) {
    const picked = pickSessionFile(entry.dir);
    if (!picked) continue;
    let stat;
    try {
      stat = fs.statSync(picked.file);
    } catch {
      continue;
    }
    if (stat.mtimeMs < cutoffMs) continue; // 粗筛：窗口外不解码
    let text;
    try {
      text = decodeSessionFile(picked.file, warnings);
    } catch (e) {
      warnings.push(`read-failed:${picked.file}:${e.message}`);
      continue;
    }
    const parsed = parseEvents(text);
    const header = parsed.header || {};
    const isSubagent = header.origin === 'subagent' || Number(header.delegationDepth || 0) > 0;
    if (isSubagent && !includeSubagents) continue;
    if (!parsed.userTexts.length) continue;
    sessions.push({
      session_id: String(header.id || entry.id),
      chat_id: null,
      chat_type: 'session',
      title: parsed.title || parsed.userTexts[0].slice(0, 40),
      last_at: Math.floor(parsed.lastTime / 1000) || Math.floor(stat.mtimeMs / 1000),
      user_texts: parsed.userTexts,
    });
  }

  sessions.sort((a, b) => b.last_at - a.last_at);
  return {
    v: 1,
    source: { host: 'dsh', store: root, window_hours: windowHours },
    session_count: sessions.length,
    sessions,
    warnings,
  };
}
