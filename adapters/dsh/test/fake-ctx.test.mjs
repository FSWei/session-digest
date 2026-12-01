/**
 * fake-ctx.test.mjs — DSH 适配器测试（node --test，无第三方依赖）。
 *
 * 覆盖：
 *   1. 多帧 zstd 拆分（真实帧格式：每行一帧）
 *   2. session.v4.jsonl.zstd → transcript 契约（含 subagent 排除、窗口粗筛）
 *   3. fake ctx.llm.stream → 真实 core CLI 落盘 → 与 Python 侧同一份 expected_digest
 *   4. llm.js 的 provider/model 解析（配置优先 / 宿主默认 / 都没有就 fail-closed）
 *   5. 命令面：apply() 注册 /session-digest，view/help 文案与 Hermes 一致
 *
 * 运行：cd adapters/dsh && node --test test/
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

import { splitFrames, frameLength } from '../lib/zstd-frames.js';
import { readTranscript, parseEvents, blocksToText } from '../lib/dsh-sessions.js';
import { resolveSelection, toGenerateOptions, streamText } from '../lib/llm.js';
import { runDigest } from '../lib/digest-run.js';
import * as bridge from '../lib/core-bridge.js';
import { resolveConfig } from '../lib/config.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..', '..');
const FIXED_RAW = fs.readFileSync(path.join(REPO, 'tests', 'fixtures', 'llm_raw_fenced.txt'), 'utf8');
const EXPECTED = JSON.parse(
  fs.readFileSync(path.join(REPO, 'tests', 'fixtures', 'expected_digest.json'), 'utf8')
);

function hasZstd() {
  return typeof zlib.zstdCompressSync === 'function' && typeof zlib.zstdDecompressSync === 'function';
}

function tmpDir(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

/** 写一个 DSH 会话文件：头部帧 + 每个事件一帧（与真实后端格式一致）。 */
function writeSessionFile(dir, events) {
  fs.mkdirSync(dir, { recursive: true });
  const frames = events.map((event) => zlib.zstdCompressSync(Buffer.from(JSON.stringify(event) + '\n', 'utf8')));
  const file = path.join(dir, 'session.v4.jsonl.zstd');
  fs.writeFileSync(file, Buffer.concat(frames));
  return file;
}

function userEvent(seq, text, time) {
  return {
    type: 'user/message',
    seq,
    time,
    data: { content: [{ type: 'text', text }] },
  };
}

/** 造一个 DSH 会话存储：两个正常会话 + 一个 subagent 会话 + 一个窗口外会话。 */
function buildStore(root, nowMs) {
  const slug = path.join(root, '--D-Test--');
  const s1 = [
    { type: 'session', version: 4, id: 'dsh-s1', createdAt: nowMs - 30 * 60_000, cwd: 'D:\\Test' },
    { type: 'session/title', seq: 1, time: nowMs - 30 * 60_000, data: { title: '双端插件改造' } },
    userEvent(2, '把 session-digest 拆成 core + 两个 adapter', nowMs - 29 * 60_000),
    userEvent(3, 'DSH 那边会话存储到底长什么样，先实测再写代码', nowMs - 28 * 60_000),
  ];
  const s2 = [
    { type: 'session', version: 4, id: 'dsh-s2', createdAt: nowMs - 2 * 3600_000, cwd: 'D:\\Test' },
    { type: 'session/title', seq: 1, time: nowMs - 2 * 3600_000, data: { title: 'STM32 小车' } },
    userEvent(2, '明天把小车 PID 参数再调一版', nowMs - 119 * 60_000),
    userEvent(3, '摄像头支架打印件到了吗', nowMs - 118 * 60_000),
  ];
  const sub = [
    { type: 'session', version: 4, id: 'dsh-sub', createdAt: nowMs - 10 * 60_000, cwd: 'D:\\Test', origin: 'subagent', delegationDepth: 1 },
    userEvent(1, '你是实现型子代理，去做子任务', nowMs - 9 * 60_000),
  ];
  const old = [
    { type: 'session', version: 4, id: 'dsh-old', createdAt: nowMs - 20 * 3600_000, cwd: 'D:\\Test' },
    userEvent(1, '这是 20 小时前的旧会话', nowMs - 20 * 3600_000),
  ];
  writeSessionFile(path.join(slug, 'dsh-s1'), s1);
  writeSessionFile(path.join(slug, 'dsh-s2'), s2);
  writeSessionFile(path.join(slug, 'dsh-sub'), sub);
  writeSessionFile(path.join(slug, 'dsh-old'), old);
  // 把窗口外那个的 mtime 一起做旧，模拟真实「很久没动」的文件
  const oldFile = path.join(slug, 'dsh-old', 'session.v4.jsonl.zstd');
  const oldTime = new Date(nowMs - 20 * 3600_000);
  fs.utimesSync(oldFile, oldTime, oldTime);
  return root;
}

function makeFakeCtx({ raw = FIXED_RAW, provider = 'fake-provider', model = 'fake-model' } = {}) {
  const calls = [];
  const registered = [];
  const ctx = {
    calls,
    registered,
    llm: {
      stream(options) {
        calls.push(options);
        return (async function* gen() {
          // 拆成两个 delta，验证流式拼接
          yield { type: 'block-start', index: 0, blockType: 'text' };
          yield { type: 'text-delta', index: 0, text: raw.slice(0, 10) };
          yield { type: 'text-delta', index: 0, text: raw.slice(10) };
          yield { type: 'block-end', index: 0, block: { type: 'text', text: raw } };
          yield { type: 'finish', reason: { kind: 'stop' } };
        })();
      },
    },
    get(name) {
      if (name === 'agentDefaultModel' && provider) {
        return { currentSelection: () => ({ provider, model }) };
      }
      return undefined;
    },
    commands: {
      register(definition) {
        registered.push(definition);
        return () => {};
      },
    },
    on() {
      return () => {};
    },
  };
  return ctx;
}

// --------------------------------------------------------------------------- //
test('zstd 多帧拆分与逐帧解压', { skip: !hasZstd() && 'node 缺 zstd 支持（需 >= 22.15）' }, () => {
  const lines = ['{"a":1}\n', '{"b":2,"text":"中文"}\n', '{"c":3}\n'];
  const frames = lines.map((l) => zlib.zstdCompressSync(Buffer.from(l, 'utf8')));
  const buf = Buffer.concat(frames);
  const parts = splitFrames(buf);
  assert.equal(parts.length, 3);
  assert.ok(parts.every((p) => p.ok));
  const decoded = Buffer.concat(parts.map((p) => zlib.zstdDecompressSync(p.buf))).toString('utf8');
  assert.equal(decoded, lines.join(''));
  // 单帧长度与实际帧字节数一致
  assert.equal(frameLength(buf, 0), frames[0].length);
  // 单次解压的跨版本行为不一致：Node 22.15 只拿第一帧；Node 26 实测会解全部拼接帧。
  // 切帧是为了跨版本一致，所以这里只断言两种已知行为之一，不把实现细节写死。
  const single = zlib.zstdDecompressSync(buf).toString('utf8');
  assert.ok(single === lines[0] || single === lines.join(''), `unexpected single-decompress: ${JSON.stringify(single)}`);
});

test('parseEvents 抽取用户文本与标题（只认 user/message 的 text block）', () => {
  const text = [
    JSON.stringify({ type: 'session', version: 4, id: 'x', createdAt: 1000 }),
    JSON.stringify({ type: 'session/title', seq: 1, time: 1100, data: { title: '标题' } }),
    JSON.stringify({ type: 'user/message', seq: 2, time: 1200, data: { content: [{ type: 'text', text: '用户说的话' }] } }),
    JSON.stringify({ type: 'assistant/message', seq: 3, time: 1300, data: { message: { content: [{ type: 'text', text: '助手的回答' }] } } }),
    JSON.stringify({ type: 'tool/call', seq: 4, time: 1400, data: { name: 'read' } }),
  ].join('\n');
  const parsed = parseEvents(text);
  assert.equal(parsed.title, '标题');
  assert.deepEqual(parsed.userTexts, ['用户说的话']);
  assert.equal(parsed.lastTime, 1400);
  assert.equal(parsed.seqMax, 4);
  assert.equal(blocksToText([{ type: 'text', text: 'a' }, { type: 'image' }]), 'a');
});

test('readTranscript 产出 transcript 契约：排除 subagent 与窗口外会话', { skip: !hasZstd() && 'node 缺 zstd 支持' }, () => {
  const nowMs = Date.now();
  const root = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const payload = readTranscript({ root, windowHours: 6, includeSubagents: false, nowMs });
  assert.equal(payload.v, 1);
  assert.equal(payload.source.host, 'dsh');
  assert.equal(payload.session_count, payload.sessions.length);
  assert.deepEqual(payload.sessions.map((s) => s.session_id), ['dsh-s1', 'dsh-s2']);
  assert.deepEqual(payload.warnings, []);
  const s1 = payload.sessions[0];
  assert.equal(s1.chat_type, 'session');
  assert.equal(s1.chat_id, null);
  assert.equal(s1.title, '双端插件改造');
  assert.equal(s1.user_texts.length, 2);
  assert.ok(typeof s1.last_at === 'number' && s1.last_at > 1e9);

  // 打开 includeSubagents 后 subagent 会话出现
  const withSub = readTranscript({ root, windowHours: 6, includeSubagents: true, nowMs });
  assert.ok(withSub.sessions.some((s) => s.session_id === 'dsh-sub'));
});

test('resolveSelection：配置优先 → 宿主默认 → 都没有则 fail-closed', () => {
  const ctx = makeFakeCtx();
  assert.deepEqual(
    (() => {
      const s = resolveSelection(ctx, {});
      return { provider: s.provider, model: s.model };
    })(),
    { provider: 'fake-provider', model: 'fake-model' }
  );
  const overridden = resolveSelection(ctx, { provider: 'p2', model: 'm2' });
  assert.equal(overridden.provider, 'p2');
  const bare = { get: () => undefined };
  assert.throws(() => resolveSelection(bare, {}), /拿不到 provider\/model/);
});

test('toGenerateOptions 把 system 拆到 options.system，用户消息用 text block', () => {
  const options = toGenerateOptions(
    [
      { role: 'system', content: '提示词' },
      { role: 'user', content: '{"a":1}' },
    ],
    { provider: 'p', model: 'm' },
    { temperature: 0.2, maxTokens: 1200 }
  );
  assert.equal(options.system, '提示词');
  assert.deepEqual(options.messages, [{ role: 'user', content: [{ type: 'text', text: '{"a":1}' }] }]);
  assert.equal(options.temperature, 0.2);
  assert.equal(options.maxTokens, 1200);
});

test('streamText 拼接 text-delta；error 终态抛错', async () => {
  const ctx = makeFakeCtx({ raw: 'hello world' });
  const text = await streamText(ctx, { provider: 'p', model: 'm', messages: [] });
  assert.equal(text.text, 'hello world');
  assert.equal(text.finish, 'stop');

  const failing = {
    llm: {
      stream() {
        return (async function* gen() {
          yield { type: 'text-delta', index: 0, text: '部分' };
          yield { type: 'finish', reason: { kind: 'error', failure: { code: 'RATE_LIMIT', message: '慢点' } } };
        })();
      },
    },
  };
  await assert.rejects(() => streamText(failing, {}), /RATE_LIMIT/);
});

test('端到端：fake ctx + 真实 core CLI 落盘，产出与 Python 侧同一份 digest', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const nowMs = Date.now();
  const home = tmpDir('dsh-home-');
  const sessionsRoot = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const cfg = resolveConfig({ home, sessionsRoot, debounceMinutes: 0, trigger: 'off' });
  const ctx = makeFakeCtx();
  const result = await runDigest(ctx, cfg, 'turn-end');
  assert.equal(result.ok, true, JSON.stringify(result));

  const snapshotPath = path.join(home, 'state', 'digest.json');
  const snapshot = JSON.parse(fs.readFileSync(snapshotPath, 'utf8'));
  // 与 Python 侧 expected fixture 逐字段一致（去掉易变的 updated_at / reason）
  assert.equal(snapshot.v, EXPECTED.v);
  assert.equal(snapshot.summary, EXPECTED.summary);
  assert.deepEqual(snapshot.projects, EXPECTED.projects);
  assert.equal(snapshot.mood, EXPECTED.mood);
  assert.deepEqual(snapshot.sessions, EXPECTED.sessions);
  assert.equal(snapshot.session_count, EXPECTED.session_count);
  assert.equal(snapshot.window_hours, EXPECTED.window_hours);
  assert.equal(snapshot.reason, 'turn-end');

  // 归档同时写了一条
  const archiveLines = fs
    .readFileSync(path.join(home, 'state', 'archive.jsonl'), 'utf8')
    .split('\n')
    .filter(Boolean);
  assert.equal(archiveLines.length, 1);

  // LLM 请求确实带了 provider/model，且提示词来自 core（不是适配器自己写的）
  assert.equal(ctx.calls.length, 1);
  assert.equal(ctx.calls[0].provider, 'fake-provider');
  assert.ok(ctx.calls[0].system.includes('他最近在忙什么'));
  assert.equal(ctx.calls[0].messages[0].role, 'user');
});

test('端到端：第二次跑被 core 去重掉，归档不增长', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const nowMs = Date.now();
  const home = tmpDir('dsh-home-');
  const sessionsRoot = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const cfg = resolveConfig({ home, sessionsRoot, debounceMinutes: 0, trigger: 'off' });
  await runDigest(makeFakeCtx(), cfg, 'turn-end');
  const before = fs.readdirSync(path.join(home, 'state')).sort();
  await runDigest(makeFakeCtx(), cfg, 'turn-end');
  const archive = fs.readFileSync(path.join(home, 'state', 'archive.jsonl'), 'utf8').split('\n').filter(Boolean);
  assert.equal(archive.length, 1, '相同 summary 应被判 dup=exact 跳过');
  assert.deepEqual(fs.readdirSync(path.join(home, 'state')).sort(), before);
});

test('端到端：debounce 窗口内第二次直接跳过，不调 LLM', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const nowMs = Date.now();
  const home = tmpDir('dsh-home-');
  const sessionsRoot = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const cfg = resolveConfig({ home, sessionsRoot, debounceMinutes: 10, trigger: 'off' });
  const first = await runDigest(makeFakeCtx(), cfg, 'turn-end');
  assert.equal(first.ok, true);
  const second = await runDigest(makeFakeCtx(), cfg, 'turn-end');
  assert.equal(second.ok, false);
  assert.equal(second.reason, 'debounced');
});

test('空会话存储：no-sessions，不写快照', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const home = tmpDir('dsh-home-');
  const emptyRoot = tmpDir('dsh-empty-');
  const cfg = resolveConfig({ home, sessionsRoot: emptyRoot, debounceMinutes: 0, trigger: 'off' });
  const result = await runDigest(makeFakeCtx(), cfg, 'turn-end');
  assert.equal(result.ok, true);
  assert.equal(result.reason, 'no-sessions');
  assert.equal(fs.existsSync(path.join(home, 'state', 'digest.json')), false);
});

test('LLM 失败：不写快照，且不抛异常到调用方', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const nowMs = Date.now();
  const home = tmpDir('dsh-home-');
  const sessionsRoot = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const cfg = resolveConfig({ home, sessionsRoot, debounceMinutes: 0, trigger: 'off' });
  const ctx = makeFakeCtx();
  ctx.llm.stream = () => {
    throw new Error('provider down');
  };
  // 第一次与重试都抛 → runDigest 捕获
  const result = await runDigest(ctx, cfg, 'turn-end');
  assert.equal(result.ok, false);
  assert.equal(result.reason, 'error');
  assert.equal(fs.existsSync(path.join(home, 'state', 'digest.json')), false);
});

test('首次输出不是 JSON → 用 retry_messages 再跑一次并成功', { skip: !hasZstd() && 'node 缺 zstd 支持' }, async () => {
  const nowMs = Date.now();
  const home = tmpDir('dsh-home-');
  const sessionsRoot = buildStore(tmpDir('dsh-sessions-'), nowMs);
  const cfg = resolveConfig({ home, sessionsRoot, debounceMinutes: 0, trigger: 'off' });
  const outs = ['抱歉，我无法输出 JSON', FIXED_RAW];
  const calls = [];
  const ctx = {
    get: () => ({ currentSelection: () => ({ provider: 'p', model: 'm' }) }),
    llm: {
      stream(options) {
        calls.push(options);
        const raw = outs[Math.min(calls.length - 1, outs.length - 1)];
        return (async function* gen() {
          yield { type: 'text-delta', index: 0, text: raw };
          yield { type: 'finish', reason: { kind: 'stop' } };
        })();
      },
    },
  };
  const result = await runDigest(ctx, cfg, 'turn-end');
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.equal(calls.length, 2);
  assert.equal(calls[1].temperature, 0, '重试必须用 0 温度');
  assert.ok(
    calls[1].messages[calls[1].messages.length - 1].content[0].text.includes('上一次输出不是合法 JSON'),
    '重试必须带 core 的重试提示'
  );
});

test('apply() 注册 /session-digest 命令，view 文案与 Hermes 一致', async () => {
  const home = tmpDir('dsh-home-');
  fs.mkdirSync(path.join(home, 'state'), { recursive: true });
  const snapshot = {
    v: 2,
    updated_at: '2026-12-01T20:35:01',
    window_hours: 6,
    summary: '他在写测试。',
    projects: ['session-digest'],
    mood: '忙碌',
    sessions: [{ chat_type: 'session', title: '写测试', gist: '测试' }],
    session_count: 1,
    reason: 'manual',
  };
  fs.writeFileSync(path.join(home, 'state', 'digest.json'), JSON.stringify(snapshot), 'utf8');

  const { apply, name, inject } = await import('../index.js');
  assert.equal(name, 'session-digest');
  assert.deepEqual(inject, ['commands', 'llm']);

  const ctx = makeFakeCtx();
  apply(ctx, { home, trigger: 'off', debounceMinutes: 0 });
  assert.equal(ctx.registered.length, 1);
  const cmd = ctx.registered[0];
  assert.equal(cmd.name, 'session-digest');
  assert.equal(cmd.input.hint, '<view|history|now|help>');

  const view = await cmd.handler({ rawInput: 'view', signal: new AbortController().signal });
  assert.equal(view.kind, 'success');
  assert.ok(view.text.includes('他在写测试。'));
  assert.ok(view.text.includes('📄 当前摘要'), 'view 首行必须与 Hermes 相同');

  const help = await cmd.handler({ rawInput: 'help', signal: new AbortController().signal });
  assert.equal(help.kind, 'success');
  assert.ok(help.text.includes('/session-digest history [N]'));

  const bogus = await cmd.handler({ rawInput: 'bogus', signal: new AbortController().signal });
  assert.equal(bogus.kind, 'error');
  assert.ok(bogus.text.includes('未知子命令'));
});

test('core-bridge 解析路径与 python 命令', () => {
  const cli = bridge.coreCliPath();
  assert.ok(cli.endsWith(path.join('core', 'bin', 'digest_cli.py')));
  assert.ok(fs.existsSync(cli));
  assert.ok(['python', 'python3'].includes(bridge.resolvePython({})) || process.env.SESSION_DIGEST_PYTHON);
});
