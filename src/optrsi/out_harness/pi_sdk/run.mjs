import { createAgentSession, DefaultResourceLoader, ModelRuntime, SessionManager, SettingsManager } from '@earendil-works/pi-coding-agent';
import { Type } from 'typebox';
import { readFileSync } from 'node:fs';

const config = JSON.parse(readFileSync(0, 'utf8'));
const apiUrl = config.bridge_url;
const authorization = `Bearer ${config.token}`;
const settings = SettingsManager.inMemory();
const loader = new DefaultResourceLoader({
  cwd: config.cwd,
  agentDir: `${config.cwd}/agent`,
  settingsManager: settings,
  noExtensions: true,
  noContextFiles: true,
  appendSystemPrompt: [config.system_prompt],
});
await loader.reload();
const runtime = await ModelRuntime.create({ authPath: `${config.cwd}/agent/auth.json`, modelsPath: null });
runtime.registerProvider('optrsi', {
  baseUrl: `${apiUrl}/v1`, apiKey: config.token, api: 'openai-completions',
  models: [{ id: config.model, name: config.model, reasoning: false, input: ['text'],
    contextWindow: 128000, maxTokens: config.max_tokens,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } }],
});
const model = runtime.getModel('optrsi', config.model);
if (!model) throw new Error('Could not register project model');
const customTools = ['get_skill_info', 'get_skill'].map(name => ({
  name,
  label: name,
  description: name === 'get_skill' ? 'Read project Skill instructions by skill_id.' : 'Read project Skill metadata by skill_id.',
  parameters: Type.Object({ skill_id: Type.String() }),
  async execute(_id, args, signal) {
    const response = await fetch(`${apiUrl}/project-tool`, {
      method: 'POST', signal, headers: { Authorization: authorization, 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, ...args }),
    });
    const result = await response.json();
    if (!response.ok || result.error) throw new Error(result.error || `Tool request failed: ${response.status}`);
    return { content: [{ type: 'text', text: JSON.stringify(result) }], details: {} };
  },
}));
const { session } = await createAgentSession({
  cwd: config.cwd, agentDir: `${config.cwd}/agent`, model, modelRuntime: runtime,
  resourceLoader: loader, sessionManager: SessionManager.inMemory(), settingsManager: settings,
  customTools, thinkingLevel: 'off',
});
try {
  await session.prompt(config.prompt);
  const answer = session.getLastAssistantText();
  const last = [...session.messages].reverse().find(message => message.role === 'assistant');
  if (!answer || last?.stopReason === 'error' || last?.stopReason === 'aborted') {
    throw new Error(last?.errorMessage || 'Pi returned no final answer');
  }
  process.stdout.write(JSON.stringify({ answer, session_id: session.sessionId }));
} finally {
  session.dispose();
}
