# Behavior-preserving changes

- Identify observable behavior through existing tests, callers, examples, and command output before changing internals.
- Record the baseline commands and outputs needed to compare behavior.
- After the change, run the same commands against the same inputs and investigate every difference.
- Keep only differences that the task explicitly requires and describe their expected effect.
