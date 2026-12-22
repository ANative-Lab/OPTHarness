import { codeActTool } from '../tools/tools.mjs';
import { react } from './react.mjs';

export const codeAct = { ...react, tools: (state, base) => [codeActTool(state, base)] };
