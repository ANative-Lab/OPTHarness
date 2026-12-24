# Security Policy

## Supported Versions

Security fixes are applied to the latest `main` branch and the most recent tagged release.

## Reporting a Vulnerability

Please do **not** report security vulnerabilities through public GitHub issues, pull requests, or discussions.

Instead, report vulnerabilities privately via **GitHub Security Advisories**:
- https://github.com/ANative-Lab/OptHarness/security/advisories/new

Please include as much of the following information as possible:
- Affected component, file path, or CLI/API endpoint
- Steps to reproduce or a minimal proof of concept
- Potential impact (e.g., credential exposure, arbitrary command execution, container escape)
- Suggested fix or mitigation, if known

We aim to acknowledge reports within **5 business days** and coordinate a fix and disclosure timeline with the reporter.

## Execution Trust Boundaries & User Responsibilities

OptHarness is an experimental research and evaluation framework that supports optional execution paths with elevated system interaction:

1. **Repository Runtime & Exported Harness SDKs (`runtime/`, `exporter/`)**:
   - Repository-task runtimes execute tools and shell commands inside Docker containers and Node.js processes. Treat untrusted prompts, YAML configs, skills, and exported wheels as untrusted code and run them only in isolated environments.
2. **External Coding Harnesses (`out_harness/` — Claude Code, Pi)**:
   - External harnesses invoke third-party CLIs/SDKs that may read/write files or execute shell commands inside task workspaces.
   - Run untrusted prompts, skills, or third-party benchmarks only inside isolated sandboxes, VMs, or containers without access to sensitive host credentials.
3. **Containerized Benchmarks (WorkBuddy Code / Harbor / Docker)**:
   - Running Docker-based benchmarks requires Docker daemon access, which carries host-level privilege implications. Review benchmark task definitions before running them on shared or production machines.
4. **API Keys & Secrets**:
   - Store provider credentials only in local `.env` files (gitignored) or process environment variables. Never commit credentials or place them in experiment config or harness YAML files checked into Git.
   - Always treat model outputs, retrieved context, and externally authored skills/memory as untrusted input.
5. **Web UI & API (`optharness web`)**:
   - The built-in FastAPI server binds to `127.0.0.1` by default and is intended for local or trusted-network development use. It does not ship with built-in multi-tenant authentication; do not expose it directly to the public internet without an authenticating reverse proxy.
