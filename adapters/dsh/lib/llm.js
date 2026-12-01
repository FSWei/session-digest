/**
 * llm.js — 用 DSH 原生 `ctx.llm` 跑摘要请求（ESM）。
 *
 * 源码事实（2026-12-01，cordis_inspect `Service.listService("llm")`）：
 *   ctx.llm.stream(options: GenerateOptions): AsyncIterable<StreamChunk>
 *   GenerateOptions = { provider, model, messages, system?, temperature?, maxTokens?, signal? }
 *   终态一定有且只有一个 finish chunk：stop | tool-calls | max-tokens | error | aborted
 *
 * 所以**不需要**外部 API、不读 key、不存 key。provider/model 来源优先级：
 *   1. 插件配置的 provider + model
 *   2. 宿主默认模型服务 ctx.get('agentDefaultModel').currentSelection()
 * 两处都拿不到就明确失败（fail-closed，绝不静默用一个猜的模型）。
 */

export function resolveSelection(ctx, config = {}) {
  const wantProvider = config.provider;
  const wantModel = config.model;
  if (wantProvider && wantModel) return { provider: wantProvider, model: wantModel };
  const svc = typeof ctx.get === 'function' ? ctx.get('agentDefaultModel') : undefined;
  if (svc && typeof svc.currentSelection === 'function') {
    const sel = svc.currentSelection();
    if (sel && sel.provider && sel.model) {
      return {
        provider: wantProvider || sel.provider,
        model: wantModel || sel.model,
        reasoningEffort: sel.reasoningEffort,
      };
    }
  }
  throw new Error(
    '拿不到 provider/model：请在插件配置里写 provider+model，或让宿主提供 agentDefaultModel 默认模型'
  );
}

/** core 的 chat 风格 messages → DSH GenerateOptions（system 单独放，其余用 block 数组）。 */
export function toGenerateOptions(messages, selection, overrides = {}) {
  const systemParts = [];
  const converted = [];
  for (const m of messages) {
    const text = typeof m.content === 'string' ? m.content : String(m.content ?? '');
    if (m.role === 'system') {
      systemParts.push(text);
      continue;
    }
    converted.push({ role: m.role, content: [{ type: 'text', text }] });
  }
  const options = { provider: selection.provider, model: selection.model, messages: converted };
  if (systemParts.length) options.system = systemParts.join('\n\n');
  if (selection.reasoningEffort) options.reasoningEffort = selection.reasoningEffort;
  if (overrides.temperature !== undefined) options.temperature = overrides.temperature;
  if (overrides.maxTokens !== undefined) options.maxTokens = overrides.maxTokens;
  if (overrides.signal) options.signal = overrides.signal;
  return options;
}

/** 流式收文本，遇终态返回 {text, finish}；错误终态抛错。 */
export async function streamText(ctx, options) {
  let text = '';
  let finish;
  for await (const chunk of ctx.llm.stream(options)) {
    if (chunk.type === 'text-delta') text += chunk.text;
    else if (chunk.type === 'finish') finish = chunk;
  }
  if (!finish) throw new Error('llm stream 没有终态 finish chunk');
  const kind = finish.reason && finish.reason.kind;
  if (kind === 'error' || kind === 'aborted') {
    const failure = (finish.reason && finish.reason.failure) || {};
    throw new Error(`llm ${kind}: ${failure.code || 'UNKNOWN'} ${failure.message || ''}`.trim());
  }
  return { text, finish: kind };
}

/** 一次完整调用：messages → 原始文本。 */
export async function complete(ctx, config, messages, attempt = 0) {
  const selection = resolveSelection(ctx, config);
  const options = toGenerateOptions(messages, selection, {
    temperature: attempt === 0 ? 0.2 : 0.0,
    maxTokens: config.maxTokens || 1200,
  });
  const { text } = await streamText(ctx, options);
  return text;
}
