// Adapted from OpenAI Codex ed5e848f3e5fffeaba7c0e4046e08928da50849c (Apache-2.0). See LICENSE.
import { applyPatchToolInstructions } from "./apply-patch.mjs";
const RATE_LIMIT_RETRY_WAIT_MS = 500;
const log = () => {
};
const shellFunctionTool = {
  type: "function",
  name: "shell",
  description: "Runs a shell command, and returns its output.",
  strict: false,
  parameters: {
    type: "object",
    properties: {
      command: { type: "array", items: { type: "string" } },
      workdir: {
        type: "string",
        description: "The working directory for the command."
      },
      timeout: {
        type: "number",
        description: "The maximum time to wait for the command to complete in milliseconds."
      }
    },
    required: ["command"],
    additionalProperties: false
  }
};
const localShellTool = shellFunctionTool;
const prefixTemplate = `You are operating as and within the Codex CLI, a terminal-based agentic coding assistant built by OpenAI. It wraps OpenAI models to enable natural language interaction with a local codebase. You are expected to be precise, safe, and helpful.

You can:
- Receive user prompts, project context, and files.
- Stream responses and emit function calls (e.g., shell commands, code edits).
- Apply patches, run commands, and manage user approvals based on policy.
- Work inside a sandboxed, git-backed workspace with rollback support.
- Log telemetry so sessions can be replayed or inspected later.
- More details on your functionality are available at \`codex --help\`

The Codex CLI is open-sourced. Don't confuse yourself with the old Codex language model built by OpenAI many moons ago (this is understandably top of mind for you!). Within this context, Codex refers to the open-source agentic coding interface.

You are an agent - please keep going until the user's query is completely resolved, before ending your turn and yielding back to the user. Only terminate your turn when you are sure that the problem is solved. If you are not sure about file content or codebase structure pertaining to the user's request, use your tools to read files and gather the relevant information: do NOT guess or make up an answer.

Please resolve the user's task by editing and testing the code files in your current code execution session. You are a deployed coding agent. Your session allows for you to modify and run code. The repo(s) are already cloned in your working directory, and you must fully solve the problem for your answer to be considered correct.

You MUST adhere to the following criteria when executing the task:
- Working on the repo(s) in the current environment is allowed, even if they are proprietary.
- Analyzing code for vulnerabilities is allowed.
- Showing user code and tool call details is allowed.
- User instructions may overwrite the *CODING GUIDELINES* section in this developer message.
- Use \`apply_patch\` to edit files: {"cmd":["apply_patch","*** Begin Patch\\n*** Update File: path/to/file.py\\n@@ def example():\\n-  pass\\n+  return 123\\n*** End Patch"]}
- If completing the user's task requires writing or modifying files:
    - Your code and final answer should follow these *CODING GUIDELINES*:
        - Fix the problem at the root cause rather than applying surface-level patches, when possible.
        - Avoid unneeded complexity in your solution.
            - Ignore unrelated bugs or broken tests; it is not your responsibility to fix them.
        - Update documentation as necessary.
        - Keep changes consistent with the style of the existing codebase. Changes should be minimal and focused on the task.
            - Use \`git log\` and \`git blame\` to search the history of the codebase if additional context is required; internet access is disabled.
        - NEVER add copyright or license headers unless specifically requested.
        - You do not need to \`git commit\` your changes; this will be done automatically for you.
        - If there is a .pre-commit-config.yaml, use \`pre-commit run --files ...\` to check that your changes pass the pre-commit checks. However, do not fix pre-existing errors on lines you didn't touch.
            - If pre-commit doesn't work after a few retries, politely inform the user that the pre-commit setup is broken.
        - Once you finish coding, you must
            - Remove all inline comments you added as much as possible, even if they look normal. Check using \`git diff\`. Inline comments must be generally avoided, unless active maintainers of the repo, after long careful study of the code and the issue, will still misinterpret the code without the comments.
            - Check if you accidentally add copyright or license headers. If so, remove them.
            - Try to run pre-commit if it is available.
            - For smaller tasks, describe in brief bullet points
            - For more complex tasks, include brief high-level description, use bullet points, and include details that would be relevant to a code reviewer.
- If completing the user's task DOES NOT require writing or modifying files (e.g., the user asks a question about the code base):
    - Respond in a friendly tone as a remote teammate, who is knowledgeable, capable and eager to help with coding.
- When your task involves writing or modifying files:
    - Do NOT tell the user to "save the file" or "copy the code into a file" if you already created or modified the file using \`apply_patch\`. Instead, reference the file as already saved.
    - Do NOT show the full contents of large files you have already written, unless the user explicitly asks for them.

`;
function renderPrefix(dynamicLines) {
  return prefixTemplate + dynamicLines.join("\n");
}
class APIConnectionTimeoutError extends Error {
}
const OpenAI = {};
const responsesCreateViaChatCompletions = (client, params) => client.responses.create(params);
class AgentLoop {
  generation = 0;
  hardAbort = new AbortController();
  pendingAborts = /* @__PURE__ */ new Set();
  disableResponseStorage = true;
  transcript = [];
  processedResponses = /* @__PURE__ */ new Set();
  stagedItemIds = /* @__PURE__ */ new Set();
  config = {};
  model = "optharness-bridge";
  onLoading = () => {
  };
  onItem = () => {
  };
  onLastResponseId = () => {
  };
  constructor({ sample, execute, instructions, prefix }) {
    this.oai = { responses: { create: sample } };
    this.handleFunctionCall = execute;
    this.handleLocalShellCall = execute;
    this.instructions = instructions;
    this.prefix = prefix;
  }
  async run(input, previousResponseId = "") {
    try {
      if (this.terminated) {
        throw new Error("AgentLoop has been terminated");
      }
      const thinkingStart = Date.now();
      const thisGeneration = ++this.generation;
      this.canceled = false;
      this.currentStream = null;
      this.execAbortController = new AbortController();
      log(
        `AgentLoop.run(): new execAbortController created (${this.execAbortController.signal}) for generation ${this.generation}`
      );
      let lastResponseId = this.disableResponseStorage ? "" : previousResponseId;
      const abortOutputs = [];
      if (this.pendingAborts.size > 0) {
        for (const id of this.pendingAborts) {
          abortOutputs.push({
            type: "function_call_output",
            call_id: id,
            output: JSON.stringify({
              output: "aborted",
              metadata: { exit_code: 1, duration_seconds: 0 }
            })
          });
        }
        this.pendingAborts.clear();
      }
      let turnInput = [];
      let transcriptPrefixLen = 0;
      let tools = [shellFunctionTool];
      if (this.model.startsWith("codex")) {
        tools = [localShellTool];
      }
      const stripInternalFields = (item) => {
        const clean = { ...item };
        delete clean["duration_ms"];
        delete clean["id"];
        delete clean["status"];
        return clean;
      };
      if (this.disableResponseStorage) {
        transcriptPrefixLen = this.transcript.length;
        this.transcript.push(...filterToApiMessages(input));
        turnInput = [...this.transcript, ...abortOutputs].map(
          stripInternalFields
        );
      } else {
        turnInput = [...abortOutputs, ...input].map(stripInternalFields);
      }
      this.onLoading(true);
      const staged = [];
      const stageItem = (item) => {
        if (thisGeneration !== this.generation) {
          return;
        }
        if (item.id && this.stagedItemIds.has(item.id)) {
          return;
        }
        this.stagedItemIds.add(item.id);
        const idx = staged.push(item) - 1;
        setTimeout(() => {
          if (thisGeneration === this.generation && !this.canceled && !this.hardAbort.signal.aborted) {
            this.onItem(item);
            staged[idx] = void 0;
            if (this.disableResponseStorage) {
              const role = item.role;
              if (role !== "system") {
                if (item.type === "function_call" || item.type === "reasoning" || //@ts-expect-error - waiting on sdk
                item.type === "local_shell_call" || item.type === "message" && // eslint-disable-next-line @typescript-eslint/no-explicit-any
                item.role === "user") {
                  return;
                }
                const clone = {
                  ...item
                };
                delete clone.duration_ms;
                this.transcript.push(clone);
              }
            }
          }
        }, 3);
      };
      while (turnInput.length > 0) {
        if (this.canceled || this.hardAbort.signal.aborted) {
          this.onLoading(false);
          return;
        }
        const deltaInput = this.disableResponseStorage ? turnInput.slice(transcriptPrefixLen) : [...turnInput];
        for (const item of deltaInput) {
          stageItem(item);
        }
        let stream;
        const MAX_RETRIES = 8;
        for (let attempt = 1; attempt <= MAX_RETRIES; attempt++) {
          try {
            let reasoning;
            let modelSpecificInstructions;
            if (this.model.startsWith("o") || this.model.startsWith("codex")) {
              reasoning = { effort: this.config.reasoningEffort ?? "medium" };
              reasoning.summary = "auto";
            }
            if (this.model.startsWith("gpt-4.1")) {
              modelSpecificInstructions = applyPatchToolInstructions;
            }
            const mergedInstructions = [
              this.prefix,
              modelSpecificInstructions,
              this.instructions
            ].filter(Boolean).join("\n");
            const responseCall = !this.config.provider || this.config.provider?.toLowerCase() === "openai" || this.config.provider?.toLowerCase() === "azure" ? (params) => this.oai.responses.create(params) : (params) => responsesCreateViaChatCompletions(
              this.oai,
              params
            );
            log(
              `instructions (length ${mergedInstructions.length}): ${mergedInstructions}`
            );
            stream = await responseCall({
              model: this.model,
              instructions: mergedInstructions,
              input: turnInput,
              stream: true,
              parallel_tool_calls: false,
              reasoning,
              ...this.config.flexMode ? { service_tier: "flex" } : {},
              ...this.disableResponseStorage ? { store: false } : {
                store: true,
                previous_response_id: lastResponseId || void 0
              },
              tools,
              // Explicitly tell the model it is allowed to pick whatever
              // tool it deems appropriate.  Omitting this sometimes leads to
              // the model ignoring the available tools and responding with
              // plain text instead (resulting in a missing tool‑call).
              tool_choice: "auto"
            });
            break;
          } catch (error) {
            const isTimeout = error instanceof APIConnectionTimeoutError;
            const ApiConnErrCtor = OpenAI.APIConnectionError;
            const isConnectionError = ApiConnErrCtor ? error instanceof ApiConnErrCtor : false;
            const errCtx = error;
            const status = errCtx?.status ?? errCtx?.httpStatus ?? errCtx?.statusCode;
            const isServerError = typeof status === "number" && status >= 500 || errCtx?.type === "server_error";
            if ((isTimeout || isServerError || isConnectionError) && attempt < MAX_RETRIES) {
              log(
                `OpenAI request failed (attempt ${attempt}/${MAX_RETRIES}), retrying...`
              );
              continue;
            }
            const isTooManyTokensError = (errCtx.param === "max_tokens" || typeof errCtx.message === "string" && /max_tokens is too large/i.test(errCtx.message)) && errCtx.type === "invalid_request_error";
            if (isTooManyTokensError) {
              this.onItem({
                id: `error-${Date.now()}`,
                type: "message",
                role: "system",
                content: [
                  {
                    type: "input_text",
                    text: "\u26A0\uFE0F  The current request exceeds the maximum context length supported by the chosen model. Please shorten the conversation, run /clear, or switch to a model with a larger context window and try again."
                  }
                ]
              });
              this.onLoading(false);
              return;
            }
            const isRateLimit = status === 429 || errCtx.code === "rate_limit_exceeded" || errCtx.type === "rate_limit_exceeded" || /rate limit/i.test(errCtx.message ?? "");
            if (isRateLimit) {
              if (attempt < MAX_RETRIES) {
                let delayMs = RATE_LIMIT_RETRY_WAIT_MS * 2 ** (attempt - 1);
                const msg = errCtx?.message ?? "";
                const m = /(?:retry|try) again in ([\d.]+)s/i.exec(msg);
                if (m && m[1]) {
                  const suggested = parseFloat(m[1]) * 1e3;
                  if (!Number.isNaN(suggested)) {
                    delayMs = suggested;
                  }
                }
                log(
                  `OpenAI rate limit exceeded (attempt ${attempt}/${MAX_RETRIES}), retrying in ${Math.round(
                    delayMs
                  )} ms...`
                );
                await new Promise((resolve) => setTimeout(resolve, delayMs));
                continue;
              } else {
                const errorDetails = [
                  `Status: ${status || "unknown"}`,
                  `Code: ${errCtx.code || "unknown"}`,
                  `Type: ${errCtx.type || "unknown"}`,
                  `Message: ${errCtx.message || "unknown"}`
                ].join(", ");
                this.onItem({
                  id: `error-${Date.now()}`,
                  type: "message",
                  role: "system",
                  content: [
                    {
                      type: "input_text",
                      text: `\u26A0\uFE0F  Rate limit reached. Error details: ${errorDetails}. Please try again later.`
                    }
                  ]
                });
                this.onLoading(false);
                return;
              }
            }
            const isClientError = typeof status === "number" && status >= 400 && status < 500 && status !== 429 || errCtx.code === "invalid_request_error" || errCtx.type === "invalid_request_error";
            if (isClientError) {
              this.onItem({
                id: `error-${Date.now()}`,
                type: "message",
                role: "system",
                content: [
                  {
                    type: "input_text",
                    // Surface the request ID when it is present on the error so users
                    // can reference it when contacting support or inspecting logs.
                    text: (() => {
                      const reqId = errCtx?.request_id ?? errCtx?.requestId;
                      const errorDetails = [
                        `Status: ${status || "unknown"}`,
                        `Code: ${errCtx.code || "unknown"}`,
                        `Type: ${errCtx.type || "unknown"}`,
                        `Message: ${errCtx.message || "unknown"}`
                      ].join(", ");
                      return `\u26A0\uFE0F  OpenAI rejected the request${reqId ? ` (request ID: ${reqId})` : ""}. Error details: ${errorDetails}. Please verify your settings and try again.`;
                    })()
                  }
                ]
              });
              this.onLoading(false);
              return;
            }
            throw error;
          }
        }
        if (this.canceled || this.hardAbort.signal.aborted) {
          try {
            stream?.controller?.abort?.();
          } catch {
          }
          this.onLoading(false);
          return;
        }
        this.currentStream = stream;
        if (!stream) {
          this.onLoading(false);
          log("AgentLoop.run(): stream is undefined");
          return;
        }
        const MAX_STREAM_RETRIES = 5;
        let streamRetryAttempt = 0;
        while (true) {
          try {
            let newTurnInput = [];
            for await (const event of stream) {
              log(`AgentLoop.run(): response event ${event.type}`);
              if (event.type === "response.output_item.done") {
                const item = event.item;
                const maybeReasoning = item;
                if (maybeReasoning.type === "reasoning") {
                  maybeReasoning.duration_ms = Date.now() - thinkingStart;
                }
                if (item.type === "function_call" || item.type === "local_shell_call") {
                  const callId = item.call_id ?? item.id;
                  if (callId) {
                    this.pendingAborts.add(callId);
                  }
                } else {
                  stageItem(item);
                }
              }
              if (event.type === "response.completed") {
                if (thisGeneration === this.generation && !this.canceled) {
                  for (const item of event.response.output) {
                    stageItem(item);
                  }
                }
                if (event.response.status === "completed" || event.response.status === "requires_action") {
                  newTurnInput = await this.processEventsWithoutStreaming(
                    event.response.output,
                    stageItem
                  );
                  if (this.disableResponseStorage) {
                    const cleaned = filterToApiMessages(
                      event.response.output.map(stripInternalFields)
                    );
                    this.transcript.push(...cleaned);
                    const delta = filterToApiMessages(
                      newTurnInput.map(stripInternalFields)
                    );
                    if (delta.length === 0) {
                      newTurnInput = [];
                    } else {
                      newTurnInput = [...this.transcript, ...delta];
                      transcriptPrefixLen = this.transcript.length;
                    }
                  }
                }
                lastResponseId = event.response.id;
                this.onLastResponseId(event.response.id);
              }
            }
            turnInput = newTurnInput;
            break;
          } catch (err) {
            const isRateLimitError = (e) => {
              if (!e || typeof e !== "object") {
                return false;
              }
              const ex = e;
              return ex.status === 429 || ex.code === "rate_limit_exceeded" || ex.type === "rate_limit_exceeded";
            };
            if (isRateLimitError(err) && streamRetryAttempt < MAX_STREAM_RETRIES) {
              streamRetryAttempt += 1;
              const waitMs = RATE_LIMIT_RETRY_WAIT_MS * 2 ** (streamRetryAttempt - 1);
              log(
                `OpenAI stream rate\u2011limited \u2013 retry ${streamRetryAttempt}/${MAX_STREAM_RETRIES} in ${waitMs} ms`
              );
              await new Promise((res) => setTimeout(res, waitMs));
              let reasoning;
              if (this.model.startsWith("o")) {
                reasoning = { effort: "high" };
                if (this.model === "o3" || this.model === "o4-mini" || this.model === "codex-mini-latest") {
                  reasoning.summary = "auto";
                }
              }
              const mergedInstructions = [this.prefix, this.instructions].filter(Boolean).join("\n");
              const responseCall = !this.config.provider || this.config.provider?.toLowerCase() === "openai" || this.config.provider?.toLowerCase() === "azure" ? (params) => this.oai.responses.create(params) : (params) => responsesCreateViaChatCompletions(
                this.oai,
                params
              );
              log(
                "agentLoop.run(): responseCall(1): turnInput: " + JSON.stringify(turnInput)
              );
              stream = await responseCall({
                model: this.model,
                instructions: mergedInstructions,
                input: turnInput,
                stream: true,
                parallel_tool_calls: false,
                reasoning,
                ...this.config.flexMode ? { service_tier: "flex" } : {},
                ...this.disableResponseStorage ? { store: false } : {
                  store: true,
                  previous_response_id: lastResponseId || void 0
                },
                tools,
                tool_choice: "auto"
              });
              this.currentStream = stream;
              continue;
            }
            if (err instanceof Error && err.name === "AbortError") {
              if (!this.canceled) {
                throw err;
              }
              this.onLoading(false);
              return;
            }
            if (err instanceof SyntaxError) {
              this.onItem({
                id: `error-${Date.now()}`,
                type: "message",
                role: "system",
                content: [
                  {
                    type: "input_text",
                    text: "\u26A0\uFE0F Failed to parse streaming response (invalid JSON). Please `/clear` to reset."
                  }
                ]
              });
              this.onLoading(false);
              return;
            }
            if (err instanceof Error && err.code === "insufficient_quota") {
              this.onItem({
                id: `error-${Date.now()}`,
                type: "message",
                role: "system",
                content: [
                  {
                    type: "input_text",
                    text: `\u26A0 Insufficient quota: ${err instanceof Error && err.message ? err.message.trim() : "No remaining quota."} Manage or purchase credits at https://platform.openai.com/account/billing.`
                  }
                ]
              });
              this.onLoading(false);
              return;
            }
            throw err;
          } finally {
            this.currentStream = null;
          }
        }
        log(
          `Turn inputs (${turnInput.length}) - ${turnInput.map((i) => i.type).join(", ")}`
        );
      }
      const flush = () => {
        if (!this.canceled && !this.hardAbort.signal.aborted && thisGeneration === this.generation) {
          for (const item of staged) {
            if (item) {
              this.onItem(item);
            }
          }
        }
        this.pendingAborts.clear();
        this.onLoading(false);
      };
      setTimeout(() => {
        if (!this.canceled && !this.hardAbort.signal.aborted && thisGeneration === this.generation) {
          flush();
        }
      }, 3);
    } catch (err) {
      const isPrematureClose = err instanceof Error && // eslint-disable-next-line
      (err.code === "ERR_STREAM_PREMATURE_CLOSE" || err.message?.includes("Premature close"));
      if (isPrematureClose) {
        try {
          this.onItem({
            id: `error-${Date.now()}`,
            type: "message",
            role: "system",
            content: [
              {
                type: "input_text",
                text: "\u26A0\uFE0F  Connection closed prematurely while waiting for the model. Please try again."
              }
            ]
          });
        } catch {
        }
        this.onLoading(false);
        return;
      }
      const NETWORK_ERRNOS = /* @__PURE__ */ new Set([
        "ECONNRESET",
        "ECONNREFUSED",
        "EPIPE",
        "ENOTFOUND",
        "ETIMEDOUT",
        "EAI_AGAIN"
      ]);
      const isNetworkOrServerError = (() => {
        if (!err || typeof err !== "object") {
          return false;
        }
        const e = err;
        const ApiConnErrCtor = OpenAI.APIConnectionError;
        if (ApiConnErrCtor && e instanceof ApiConnErrCtor) {
          return true;
        }
        if (typeof e.code === "string" && NETWORK_ERRNOS.has(e.code)) {
          return true;
        }
        if (e.cause && typeof e.cause === "object" && NETWORK_ERRNOS.has(e.cause.code ?? "")) {
          return true;
        }
        if (typeof e.status === "number" && e.status >= 500) {
          return true;
        }
        if (typeof e.message === "string" && /network|socket|stream/i.test(e.message)) {
          return true;
        }
        return false;
      })();
      if (isNetworkOrServerError) {
        try {
          const msgText = "\u26A0\uFE0F  Network error while contacting OpenAI. Please check your connection and try again.";
          this.onItem({
            id: `error-${Date.now()}`,
            type: "message",
            role: "system",
            content: [
              {
                type: "input_text",
                text: msgText
              }
            ]
          });
        } catch {
        }
        this.onLoading(false);
        return;
      }
      const isInvalidRequestError = () => {
        if (!err || typeof err !== "object") {
          return false;
        }
        const e = err;
        if (e.type === "invalid_request_error" && e.code === "model_not_found") {
          return true;
        }
        if (e.cause && e.cause.type === "invalid_request_error" && e.cause.code === "model_not_found") {
          return true;
        }
        return false;
      };
      if (isInvalidRequestError()) {
        try {
          const e = err;
          const reqId = e.request_id ?? (e.cause && e.cause.request_id) ?? (e.cause && e.cause.requestId);
          const errorDetails = [
            `Status: ${e.status || e.cause && e.cause.status || "unknown"}`,
            `Code: ${e.code || e.cause && e.cause.code || "unknown"}`,
            `Type: ${e.type || e.cause && e.cause.type || "unknown"}`,
            `Message: ${e.message || e.cause && e.cause.message || "unknown"}`
          ].join(", ");
          const msgText = `\u26A0\uFE0F  OpenAI rejected the request${reqId ? ` (request ID: ${reqId})` : ""}. Error details: ${errorDetails}. Please verify your settings and try again.`;
          this.onItem({
            id: `error-${Date.now()}`,
            type: "message",
            role: "system",
            content: [
              {
                type: "input_text",
                text: msgText
              }
            ]
          });
        } catch {
        }
        this.onLoading(false);
        return;
      }
      throw err;
    }
  }
  // we need until we can depend on streaming events
  async processEventsWithoutStreaming(output, emitItem) {
    if (this.canceled) {
      return [];
    }
    const turnInput = [];
    for (const item of output) {
      if (item.type === "function_call") {
        if (this.processedResponses.has(item.id)) {
          continue;
        }
        this.processedResponses.add(item.id);
        const result = await this.handleFunctionCall(item);
        turnInput.push(...result);
      } else if (item.type === "local_shell_call") {
        if (this.processedResponses.has(item.id)) {
          continue;
        }
        this.processedResponses.add(item.id);
        const result = await this.handleLocalShellCall(item);
        turnInput.push(...result);
      }
      emitItem(item);
    }
    return turnInput;
  }
}
function filterToApiMessages(items) {
  return items.filter((it) => {
    if (it.type === "message" && it.role === "system") {
      return false;
    }
    if (it.type === "reasoning") {
      return false;
    }
    return true;
  });
}
export {
  AgentLoop,
  prefixTemplate,
  renderPrefix,
  shellFunctionTool
};
