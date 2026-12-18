import { setTimeout as sleep } from 'node:timers/promises';

export const retries = {
  noRetry: () => null,
  backoff: (attempt, error) => attempt < 3 && error.transient ? 2000 * 2 ** attempt : null,
};

export async function openaiChat({ provider, messages, tools = [], retry, signal, onEvent = () => {},
  fetchImpl = fetch, sleepImpl = sleep }) {
  const request = { model: provider.model, messages };
  if (tools.length) request.tools = tools;
  for (let attempt = 0; ; attempt++) {
    try {
      const requestSignal = AbortSignal.timeout(180_000);
      const response = await fetchImpl(`${provider.baseUrl.replace(/\/+$/, '')}/chat/completions`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${provider.apiKey}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
        signal: signal ? AbortSignal.any([signal, requestSignal]) : requestSignal,
      });
      if (!response.ok) {
        const error = new Error(`Model API HTTP ${response.status}`);
        error.transient = [408, 429].includes(response.status) || response.status >= 500 && response.status <= 599;
        throw error;
      }
      const data = await response.json();
      const choice = data.choices?.[0];
      if (!choice?.message || (!choice.message.content && !choice.message.tool_calls?.length)) {
        throw new Error('Model API returned an empty assistant response');
      }
      return { message: { ...choice.message, role: 'assistant' }, model: data.model,
        finishReason: choice.finish_reason, usage: {
          input: data.usage?.prompt_tokens ?? 0, output: data.usage?.completion_tokens ?? 0,
          reasoning: data.usage?.completion_tokens_details?.reasoning_tokens ?? 0,
        } };
    } catch (error) {
      if (signal?.aborted) throw error;
      if (error instanceof TypeError || error.name === 'TimeoutError') error.transient = true;
      if (error.cause?.code && !error.message.includes(error.cause.code)) {
        error.message += ` (${error.cause.code})`;
      }
      const delay = retry(attempt, error);
      if (delay === null) throw error;
      onEvent({ type: 'api_retry', attempt: attempt + 1, delayMs: delay, error: error.message });
      await sleepImpl(delay, undefined, { signal });
    }
  }
}

export function parseObject(text) {
  const trimmed = text.trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
  try {
    return JSON.parse(trimmed);
  } catch (originalError) {
    const start = trimmed.indexOf('{');
    let depth = 0;
    let quoted = false;
    let escaped = false;
    for (let index = start; start >= 0 && index < trimmed.length; index++) {
      const char = trimmed[index];
      if (quoted) {
        if (escaped) escaped = false;
        else if (char === '\\') escaped = true;
        else if (char === '"') quoted = false;
      } else if (char === '"') quoted = true;
      else if (char === '{') depth++;
      else if (char === '}' && --depth === 0) return JSON.parse(trimmed.slice(start, index + 1));
    }
    throw originalError;
  }
}
