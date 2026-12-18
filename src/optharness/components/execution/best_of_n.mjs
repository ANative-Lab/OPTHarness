import { compose } from '../../builder/repository.mjs';
import { react } from './react.mjs';

async function runBestOfN({ instruction, provider, resolved, environment, onEvent, signal, componentOverrides }, { runCandidate, acceptedWithoutRepair }) {
  const began = Date.now();
  const candidates = [];
  const candidateResolved = compose({ mechanisms: { ...resolved.mechanisms, execution: 'react' } }, { legacy: true });
  try {
    for (let index = 0; index < 3; index++) {
      const candidate = { index: index + 1, environment: null, attempts: [] };
      candidates.push(candidate);
      for (let attempt = 1; attempt <= 3; attempt++) {
        candidate.environment = environment.fork();
        candidate.checkpoint = null;
        candidate.result = await runCandidate({ instruction, provider, resolved: candidateResolved,
          environment: candidate.environment,
          onEvent: event => onEvent({ ...event, candidate: index + 1, attempt }), signal, componentOverrides,
          disableRepair: true }, { onVerified: checkpoint => { candidate.checkpoint = checkpoint; } });
        candidate.attempts.push(candidate.result);
        if (candidate.result.stopReason === 'stop') break;
        candidate.environment.dispose();
        candidate.environment = null;
        onEvent({ type: 'candidate_retry', candidate: index + 1, attempt,
          error: candidate.result.error });
      }
      if (candidate.result.stopReason !== 'stop') {
        throw new Error(`Best-of-N candidate ${index + 1} failed: ${candidate.result.error ?? 'execution incomplete'}`);
      }
      candidate.patch = candidate.environment.patch();
      candidate.passed = candidate.result.verification?.passed ?? 0;
    }
    const selected = candidates.reduce((best, item) => item.passed > best.passed ? item : best, candidates[0]);
    const selectionResults = candidates.map(item => ({ index: item.index, passed: item.passed,
      total: item.result.verification?.total ?? 0, stopReason: item.result.stopReason }));
    if (selected.checkpoint && !acceptedWithoutRepair(selected.checkpoint.verificationA)) {
      selected.result = await runCandidate({ instruction, provider, resolved: candidateResolved,
        environment: selected.environment,
        onEvent: event => onEvent({ ...event, candidate: selected.index }), signal, componentOverrides,
      }, { verifiedCandidate: selected.checkpoint });
    }
    environment.restorePatch(selected.environment.patch());
    return { ...selected.result, runtime: 'native', model: provider.model,
      preset: resolved.preset, overrides: resolved.overrides, mechanisms: resolved.mechanisms,
      initial_mechanisms: resolved.mechanisms, seconds: (Date.now() - began) / 1000,
      rounds: candidates.reduce((sum, item) => sum + item.attempts.slice(0, -1)
        .reduce((total, attempt) => total + attempt.rounds, 0) + item.result.rounds, 0),
      tool_calls: candidates.reduce((sum, item) => sum + item.attempts.slice(0, -1)
        .reduce((total, attempt) => total + attempt.tool_calls, 0) + item.result.tool_calls, 0),
      best_of_n: { n: 3, selected: selected.index, candidates: selectionResults },
      trace: candidates.flatMap(item => [...item.attempts.slice(0, -1).flatMap(attempt => attempt.trace),
        ...item.result.trace]) };
  } finally {
    for (const candidate of candidates) candidate.environment?.dispose();
  }
}


export const bestOfN = { ...react, orchestrate: runBestOfN };
