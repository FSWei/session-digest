'use strict';
// 验证 DSH session.v4.jsonl.zstd 是否为「多帧 zstd 拼接」（Node 22.15 单次解压只拿到第一帧；Node 26 会解全部）
const fs = require('node:fs');
const zlib = require('node:zlib');
const path = require('node:path');

const f = process.argv[2];
const buf = fs.readFileSync(f);
console.log('file size:', buf.length);

// 1) 单次同步解压
const once = zlib.zstdDecompressSync(buf);
console.log('sync single-shot decoded:', once.length, 'bytes ->', JSON.stringify(once.toString('utf8').slice(0, 120)));

// 2) 流式解压（是否跨帧？）
const s = zlib.createZstdDecompress();
const chunks = [];
s.on('data', (c) => chunks.push(c));
s.on('end', () => {
  const all = Buffer.concat(chunks);
  const text = all.toString('utf8');
  const lines = text.split('\n').filter((l) => l.trim());
  console.log('stream decoded:', all.length, 'bytes,', lines.length, 'lines');
  const types = new Map();
  const samples = new Map();
  for (const l of lines) {
    let o;
    try { o = JSON.parse(l); } catch { types.set('<invalid>', (types.get('<invalid>') || 0) + 1); continue; }
    const t = String(o.type ?? '<none>');
    types.set(t, (types.get(t) || 0) + 1);
    if (!samples.has(t)) samples.set(t, o);
  }
  console.log('\ntype distribution:');
  for (const [t, n] of [...types.entries()].sort((a, b) => b[1] - a[1])) {
    console.log('  ', String(n).padStart(5), t, '| keys:', Object.keys(samples.get(t) || {}).join(','));
  }
  console.log('\nsamples:');
  for (const [t, o] of samples) console.log('[' + t + ']', JSON.stringify(o).slice(0, 700));
});
s.on('error', (e) => console.error('stream error:', e.message));
s.end(buf);
