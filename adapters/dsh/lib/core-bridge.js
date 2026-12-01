/**
 * core-bridge.js — 调用 Python core 的唯一通道（ESM）。
 *
 * 为什么跨进程：core 是纯 Python（两端共用），DSH 适配器是 JS。中间只走
 * 「文件 + 单行 JSON on stdout」契约，不共享内存、不复制策略代码。
 *
 * stdout 解析失败按协议错误 fail-closed 处理，不猜、不静默返回空摘要。
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const HERE = path.dirname(fileURLToPath(import.meta.url));

const DEFAULT_PYTHON = process.platform === 'win32' ? 'python' : 'python3';

export function coreCliPath() {
  return path.resolve(HERE, '..', '..', '..', 'core', 'bin', 'digest_cli.py');
}

export function resolveHome(config = {}) {
  return (
    config.home ||
    process.env.SESSION_DIGEST_HOME ||
    path.join(os.homedir(), '.session-digest')
  );
}

export function resolvePython(config = {}) {
  return config.python || process.env.SESSION_DIGEST_PYTHON || DEFAULT_PYTHON;
}

/** 跑一次 core CLI，返回 {code, stdout, stderr, json, error, command}。 */
export function runCore(config = {}, args, options = {}) {
  const python = resolvePython(config);
  const cli = coreCliPath();
  if (!fs.existsSync(cli)) {
    throw new Error(`找不到 core CLI: ${cli}`);
  }
  const fullArgs = [cli, '--home', resolveHome(config)];
  if (config.configPath) fullArgs.push('--config', config.configPath);
  fullArgs.push(...args);
  const proc = spawnSync(python, fullArgs, {
    input: options.input,
    encoding: 'utf8',
    timeout: options.timeoutMs || 120000,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    windowsHide: true,
  });
  const stdout = (proc.stdout || '').trim();
  const stderr = (proc.stderr || '').trim();
  let parsed = null;
  if (stdout) {
    try {
      parsed = JSON.parse(stdout.split('\n').filter(Boolean).pop());
    } catch {
      parsed = null;
    }
  }
  return {
    code: proc.status,
    stdout,
    stderr,
    json: parsed,
    error: proc.error ? String(proc.error.message) : null,
    command: `${python} ${fullArgs.join(' ')}`,
  };
}

function expectJson(result, what) {
  if (result.error) throw new Error(`core ${what} 启动失败: ${result.error} (${result.command})`);
  if (!result.json) {
    throw new Error(
      `core ${what} 没有返回 JSON（exit=${result.code}）: ${(result.stderr || result.stdout || '').slice(0, 400)}`
    );
  }
  return result.json;
}

export function claim(config, gapMinutes) {
  return expectJson(runCore(config, ['claim', '--min-gap-minutes', String(gapMinutes)]), 'claim');
}

export function prepare(config, transcriptPath, reason, gapMinutes) {
  const args = ['prepare', '--transcript', transcriptPath, '--reason', reason || 'cron'];
  if (gapMinutes > 0) args.push('--claim-gap-minutes', String(gapMinutes));
  return expectJson(runCore(config, args), 'prepare');
}

export function finish(config, planPath, rawText) {
  return expectJson(
    runCore(config, ['finish', '--plan', planPath, '--raw', '-'], { input: rawText }),
    'finish'
  );
}

export function runOnce(config, transcriptPath, reason) {
  const args = ['run', '--transcript', transcriptPath, '--reason', reason || 'cron'];
  if (config.llmCommand) args.push('--llm-cmd', config.llmCommand);
  return expectJson(runCore(config, args), 'run');
}

export function view(config) {
  return runCore(config, ['view']);
}

export function history(config, n) {
  return runCore(config, ['history', String(n || 10)]);
}

export function writeTempJson(dataDir, name, value) {
  const dir = path.join(dataDir, 'tmp');
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${name}-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.json`);
  fs.writeFileSync(file, JSON.stringify(value), 'utf8');
  return file;
}

export function writeTempText(dataDir, name, value) {
  const dir = path.join(dataDir, 'tmp');
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${name}-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.txt`);
  fs.writeFileSync(file, String(value ?? ''), 'utf8');
  return file;
}

export function cleanup(files) {
  for (const f of files) {
    try {
      if (f) fs.unlinkSync(f);
    } catch {
      /* 忽略：临时文件删不掉不影响结果 */
    }
  }
}
