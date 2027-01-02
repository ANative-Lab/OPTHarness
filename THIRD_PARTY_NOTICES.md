# Third-party components

The following files were recovered from the project's previously distributed
Harness4 and Harness5 1.0.1 wheels. The component adapters route model calls
through the configured host and execute repository tools in the task container.
The upstream projects do not endorse these profiles.

- Pi Agent Core, Pi AI, Pi Coding Agent, Pi Schema and Pi Telemetry 1.7.0 by
  Earendil Inc. are distributed under the MIT license. The [Pi runtime bundles](src/optharness/components/upstream/pi)
  retain the [license](src/optharness/components/upstream/pi/LICENSE) and
  [bundled dependency notices](src/optharness/components/upstream/pi/THIRD_PARTY_NOTICES.txt).
  See [Pi Agent Core 1.7.0](https://www.npmjs.com/package/@earendil-works/pi-agent-core/v/1.7.0).
- The [Codex adapters](src/optharness/components/upstream/codex) include a
  JavaScript adaptation of the [historical TypeScript agent loop and patch parser](https://github.com/openai/codex/tree/ed5e848f3e5fffeaba7c0e4046e08928da50849c/codex-cli/src/utils/agent)
  and a memory prompt distributed under the [Apache 2.0 license](src/optharness/components/upstream/codex/LICENSE).
  The bundled OpenAI skill-creator example retains its
  [separate license](src/optharness/components/upstream/codex/skills/skill-creator/license.txt).
  These files implement a historical workflow and do not include a hosted model.

The exporter includes the applicable license files with each selected component.
