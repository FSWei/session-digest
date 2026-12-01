/**
 * config.js — DSH 适配器的配置解析（ESM）。
 *
 * 分工原则（规范 §2.2 规则一份）：
 *   - 摘要阈值（window_hours / max_sessions / dedupe_ratio …）只在 core 的
 *     `<home>/config.json` 里，适配器不复制、不覆盖。
 *   - 本文件只管「宿主侧怎么装、往哪读、怎么调度」：数据根、会话根、python、
 *     provider/model、触发方式、去抖窗口。
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { resolveHome, resolvePython } from './core-bridge.js';

export const PLUGIN_NAME = 'session-digest';

export const DEFAULTS = {
  enabled: true,
  home: '',
  sessionsRoot: '',
  python: '',
  configPath: '',
  provider: '',
  model: '',
  maxTokens: 1200,
  includeSubagents: false,
  trigger: 'turn-end', // off | turn-end
  debounceMinutes: 10,
  timeoutMs: 180000,
};

/** 解析最终配置；空字符串一律视为「用默认」。 */
export function resolveConfig(config = {}) {
  const merged = { ...DEFAULTS };
  for (const [key, value] of Object.entries(config || {})) {
    if (value === '' || value === null || value === undefined) continue;
    merged[key] = value;
  }
  const home = resolveHome({ home: merged.home });
  const sessionsRoot =
    merged.sessionsRoot ||
    process.env.SESSION_DIGEST_DSH_SESSIONS ||
    path.join(process.env.DSH_HOME || path.join(os.homedir() || '.', 'dsh'), 'sessions');
  const coreConfigPath = merged.configPath || path.join(home, 'config.json');
  return {
    ...merged,
    home,
    sessionsRoot,
    python: resolvePython({ python: merged.python }),
    coreConfigPath,
    enabled: merged.enabled !== false,
    includeSubagents: merged.includeSubagents === true,
  };
}

/**
 * 读 core 的 config.json 里的 window_hours，仅用于「哪些文件值得解码」的粗筛。
 * 真正的窗口裁剪在 core 里做；这里读的是同一个文件，不是第二份真值。
 */
export function readWindowHours(cfg, fallback = 6) {
  try {
    const raw = JSON.parse(fs.readFileSync(cfg.coreConfigPath, 'utf8'));
    const hours = Number(raw.window_hours);
    if (Number.isFinite(hours) && hours > 0) return hours;
  } catch {
    /* 没有 config.json 就用 core 的默认值 */
  }
  return fallback;
}

export function ensureDirs(cfg) {
  fs.mkdirSync(cfg.home, { recursive: true });
  fs.mkdirSync(path.join(cfg.home, 'tmp'), { recursive: true });
  return cfg;
}
