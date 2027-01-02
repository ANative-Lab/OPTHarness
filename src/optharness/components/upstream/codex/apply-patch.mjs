// OpenAI Codex ed5e848f3e5fffeaba7c0e4046e08928da50849c, codex-cli/src/utils/agent/apply-patch.ts and parse-apply-patch.ts (Apache-2.0). See LICENSE.

// dist/upstream-source/codex-ts/utils_agent_apply-patch.ts
import fs from "fs";
import path from "path";

// dist/upstream-source/codex-ts/parse-apply-patch.ts
var PATCH_PREFIX = "*** Begin Patch\n";
var PATCH_SUFFIX = "\n*** End Patch";
var ADD_FILE_PREFIX = "*** Add File: ";
var DELETE_FILE_PREFIX = "*** Delete File: ";
var UPDATE_FILE_PREFIX = "*** Update File: ";
var MOVE_FILE_TO_PREFIX = "*** Move to: ";
var END_OF_FILE_PREFIX = "*** End of File";
var HUNK_ADD_LINE_PREFIX = "+";

// dist/upstream-source/codex-ts/utils_agent_apply-patch.ts
var ActionType = /* @__PURE__ */ ((ActionType2) => {
  ActionType2["ADD"] = "add";
  ActionType2["DELETE"] = "delete";
  ActionType2["UPDATE"] = "update";
  return ActionType2;
})(ActionType || {});
function assemble_changes(orig, updatedFiles) {
  const commit = { changes: {} };
  for (const [p, newContent] of Object.entries(updatedFiles)) {
    const oldContent = orig[p];
    if (oldContent === newContent) {
      continue;
    }
    if (oldContent !== void 0 && newContent !== void 0) {
      commit.changes[p] = {
        type: "update" /* UPDATE */,
        old_content: oldContent,
        new_content: newContent
      };
    } else if (newContent !== void 0) {
      commit.changes[p] = {
        type: "add" /* ADD */,
        new_content: newContent
      };
    } else if (oldContent !== void 0) {
      commit.changes[p] = {
        type: "delete" /* DELETE */,
        old_content: oldContent
      };
    } else {
      throw new Error("Unexpected state in assemble_changes");
    }
  }
  return commit;
}
var DiffError = class extends Error {
};
var Parser = class {
  current_files;
  lines;
  index = 0;
  patch = { actions: {} };
  fuzz = 0;
  constructor(currentFiles, lines) {
    this.current_files = currentFiles;
    this.lines = lines;
  }
  is_done(prefixes) {
    if (this.index >= this.lines.length) {
      return true;
    }
    if (prefixes && prefixes.some((p) => this.lines[this.index].startsWith(p.trim()))) {
      return true;
    }
    return false;
  }
  startswith(prefix) {
    const prefixes = Array.isArray(prefix) ? prefix : [prefix];
    return prefixes.some((p) => this.lines[this.index].startsWith(p));
  }
  read_str(prefix = "", returnEverything = false) {
    if (this.index >= this.lines.length) {
      throw new DiffError(`Index: ${this.index} >= ${this.lines.length}`);
    }
    if (this.lines[this.index].startsWith(prefix)) {
      const text = returnEverything ? this.lines[this.index] : this.lines[this.index].slice(prefix.length);
      this.index += 1;
      return text ?? "";
    }
    return "";
  }
  parse() {
    while (!this.is_done([PATCH_SUFFIX])) {
      let path2 = this.read_str(UPDATE_FILE_PREFIX);
      if (path2) {
        if (this.patch.actions[path2]) {
          throw new DiffError(`Update File Error: Duplicate Path: ${path2}`);
        }
        const moveTo = this.read_str(MOVE_FILE_TO_PREFIX);
        if (!(path2 in this.current_files)) {
          throw new DiffError(`Update File Error: Missing File: ${path2}`);
        }
        const text = this.current_files[path2];
        const action = this.parse_update_file(text ?? "");
        action.move_path = moveTo || void 0;
        this.patch.actions[path2] = action;
        continue;
      }
      path2 = this.read_str(DELETE_FILE_PREFIX);
      if (path2) {
        if (this.patch.actions[path2]) {
          throw new DiffError(`Delete File Error: Duplicate Path: ${path2}`);
        }
        if (!(path2 in this.current_files)) {
          throw new DiffError(`Delete File Error: Missing File: ${path2}`);
        }
        this.patch.actions[path2] = { type: "delete" /* DELETE */, chunks: [] };
        continue;
      }
      path2 = this.read_str(ADD_FILE_PREFIX);
      if (path2) {
        if (this.patch.actions[path2]) {
          throw new DiffError(`Add File Error: Duplicate Path: ${path2}`);
        }
        if (path2 in this.current_files) {
          throw new DiffError(`Add File Error: File already exists: ${path2}`);
        }
        this.patch.actions[path2] = this.parse_add_file();
        continue;
      }
      throw new DiffError(`Unknown Line: ${this.lines[this.index]}`);
    }
    if (!this.startswith(PATCH_SUFFIX.trim())) {
      throw new DiffError("Missing End Patch");
    }
    this.index += 1;
  }
  parse_update_file(text) {
    const action = { type: "update" /* UPDATE */, chunks: [] };
    const fileLines = text.split("\n");
    let index = 0;
    while (!this.is_done([
      PATCH_SUFFIX,
      UPDATE_FILE_PREFIX,
      DELETE_FILE_PREFIX,
      ADD_FILE_PREFIX,
      END_OF_FILE_PREFIX
    ])) {
      const defStr = this.read_str("@@ ");
      let sectionStr = "";
      if (!defStr && this.lines[this.index] === "@@") {
        sectionStr = this.lines[this.index];
        this.index += 1;
      }
      if (!(defStr || sectionStr || index === 0)) {
        throw new DiffError(`Invalid Line:
${this.lines[this.index]}`);
      }
      if (defStr.trim()) {
        let found = false;
        const canonLocal = (s) => s.normalize("NFC").replace(
          /./gu,
          (c) => ({
            "-": "-",
            "\u2010": "-",
            "\u2011": "-",
            "\u2012": "-",
            "\u2013": "-",
            "\u2014": "-",
            "\u2212": "-",
            '"': '"',
            "\u201C": '"',
            "\u201D": '"',
            "\u201E": '"',
            "\xAB": '"',
            "\xBB": '"',
            "'": "'",
            "\u2018": "'",
            "\u2019": "'",
            "\u201B": "'",
            "\xA0": " ",
            "\u202F": " "
          })[c] ?? c
        );
        if (!fileLines.slice(0, index).some((s) => canonLocal(s) === canonLocal(defStr))) {
          for (let i = index; i < fileLines.length; i++) {
            if (canonLocal(fileLines[i]) === canonLocal(defStr)) {
              index = i + 1;
              found = true;
              break;
            }
          }
        }
        if (!found && !fileLines.slice(0, index).some((s) => canonLocal(s.trim()) === canonLocal(defStr.trim()))) {
          for (let i = index; i < fileLines.length; i++) {
            if (canonLocal(fileLines[i].trim()) === canonLocal(defStr.trim())) {
              index = i + 1;
              this.fuzz += 1;
              found = true;
              break;
            }
          }
        }
      }
      const [nextChunkContext, chunks, endPatchIndex, eof] = peek_next_section(
        this.lines,
        this.index
      );
      const [newIndex, fuzz] = find_context(
        fileLines,
        nextChunkContext,
        index,
        eof
      );
      if (newIndex === -1) {
        const ctxText = nextChunkContext.join("\n");
        if (eof) {
          throw new DiffError(`Invalid EOF Context ${index}:
${ctxText}`);
        } else {
          throw new DiffError(`Invalid Context ${index}:
${ctxText}`);
        }
      }
      this.fuzz += fuzz;
      for (const ch of chunks) {
        ch.orig_index += newIndex;
        action.chunks.push(ch);
      }
      index = newIndex + nextChunkContext.length;
      this.index = endPatchIndex;
    }
    return action;
  }
  parse_add_file() {
    const lines = [];
    while (!this.is_done([
      PATCH_SUFFIX,
      UPDATE_FILE_PREFIX,
      DELETE_FILE_PREFIX,
      ADD_FILE_PREFIX
    ])) {
      const s = this.read_str();
      if (!s.startsWith(HUNK_ADD_LINE_PREFIX)) {
        throw new DiffError(`Invalid Add File Line: ${s}`);
      }
      lines.push(s.slice(1));
    }
    return {
      type: "add" /* ADD */,
      new_file: lines.join("\n"),
      chunks: []
    };
  }
};
function find_context_core(lines, context, start) {
  const PUNCT_EQUIV = {
    // Hyphen / dash variants --------------------------------------------------
    /* U+002D HYPHEN-MINUS */
    "-": "-",
    /* U+2010 HYPHEN */
    "\u2010": "-",
    /* U+2011 NO-BREAK HYPHEN */
    "\u2011": "-",
    /* U+2012 FIGURE DASH */
    "\u2012": "-",
    /* U+2013 EN DASH */
    "\u2013": "-",
    /* U+2014 EM DASH */
    "\u2014": "-",
    /* U+2212 MINUS SIGN */
    "\u2212": "-",
    // Double quotes -----------------------------------------------------------
    /* U+0022 QUOTATION MARK */
    '"': '"',
    /* U+201C LEFT DOUBLE QUOTATION MARK */
    "\u201C": '"',
    /* U+201D RIGHT DOUBLE QUOTATION MARK */
    "\u201D": '"',
    /* U+201E DOUBLE LOW-9 QUOTATION MARK */
    "\u201E": '"',
    /* U+00AB LEFT-POINTING DOUBLE ANGLE QUOTATION MARK */
    "\xAB": '"',
    /* U+00BB RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK */
    "\xBB": '"',
    // Single quotes -----------------------------------------------------------
    /* U+0027 APOSTROPHE */
    "'": "'",
    /* U+2018 LEFT SINGLE QUOTATION MARK */
    "\u2018": "'",
    /* U+2019 RIGHT SINGLE QUOTATION MARK */
    "\u2019": "'",
    /* U+201B SINGLE HIGH-REVERSED-9 QUOTATION MARK */
    "\u201B": "'",
    // Spaces ------------------------------------------------------------------
    /* U+00A0 NO-BREAK SPACE */
    "\xA0": " ",
    /* U+202F NARROW NO-BREAK SPACE */
    "\u202F": " "
  };
  const canon = (s) => s.normalize("NFC").replace(/./gu, (c) => PUNCT_EQUIV[c] ?? c);
  if (context.length === 0) {
    return [start, 0];
  }
  const canonicalContext = canon(context.join("\n"));
  for (let i = start; i < lines.length; i++) {
    const segment = canon(lines.slice(i, i + context.length).join("\n"));
    if (segment === canonicalContext) {
      return [i, 0];
    }
  }
  for (let i = start; i < lines.length; i++) {
    const segment = canon(
      lines.slice(i, i + context.length).map((s) => s.trimEnd()).join("\n")
    );
    const ctx = canon(context.map((s) => s.trimEnd()).join("\n"));
    if (segment === ctx) {
      return [i, 1];
    }
  }
  for (let i = start; i < lines.length; i++) {
    const segment = canon(
      lines.slice(i, i + context.length).map((s) => s.trim()).join("\n")
    );
    const ctx = canon(context.map((s) => s.trim()).join("\n"));
    if (segment === ctx) {
      return [i, 100];
    }
  }
  return [-1, 0];
}
function find_context(lines, context, start, eof) {
  if (eof) {
    let [newIndex, fuzz] = find_context_core(
      lines,
      context,
      lines.length - context.length
    );
    if (newIndex !== -1) {
      return [newIndex, fuzz];
    }
    [newIndex, fuzz] = find_context_core(lines, context, start);
    return [newIndex, fuzz + 1e4];
  }
  return find_context_core(lines, context, start);
}
function peek_next_section(lines, initialIndex) {
  let index = initialIndex;
  const old = [];
  let delLines = [];
  let insLines = [];
  const chunks = [];
  let mode = "keep";
  while (index < lines.length) {
    const s = lines[index];
    if ([
      "@@",
      PATCH_SUFFIX,
      UPDATE_FILE_PREFIX,
      DELETE_FILE_PREFIX,
      ADD_FILE_PREFIX,
      END_OF_FILE_PREFIX
    ].some((p) => s.startsWith(p.trim()))) {
      break;
    }
    if (s === "***") {
      break;
    }
    if (s.startsWith("***")) {
      throw new DiffError(`Invalid Line: ${s}`);
    }
    index += 1;
    const lastMode = mode;
    let line = s;
    if (line[0] === HUNK_ADD_LINE_PREFIX) {
      mode = "add";
    } else if (line[0] === "-") {
      mode = "delete";
    } else if (line[0] === " ") {
      mode = "keep";
    } else {
      mode = "keep";
      line = " " + line;
    }
    line = line.slice(1);
    if (mode === "keep" && lastMode !== mode) {
      if (insLines.length || delLines.length) {
        chunks.push({
          orig_index: old.length - delLines.length,
          del_lines: delLines,
          ins_lines: insLines
        });
      }
      delLines = [];
      insLines = [];
    }
    if (mode === "delete") {
      delLines.push(line);
      old.push(line);
    } else if (mode === "add") {
      insLines.push(line);
    } else {
      old.push(line);
    }
  }
  if (insLines.length || delLines.length) {
    chunks.push({
      orig_index: old.length - delLines.length,
      del_lines: delLines,
      ins_lines: insLines
    });
  }
  if (index < lines.length && lines[index] === END_OF_FILE_PREFIX) {
    index += 1;
    return [old, chunks, index, true];
  }
  return [old, chunks, index, false];
}
function text_to_patch(text, orig) {
  const lines = text.trim().split("\n");
  if (lines.length < 2 || !(lines[0] ?? "").startsWith(PATCH_PREFIX.trim()) || lines[lines.length - 1] !== PATCH_SUFFIX.trim()) {
    let reason = "Invalid patch text: ";
    if (lines.length < 2) {
      reason += "Patch text must have at least two lines.";
    } else if (!(lines[0] ?? "").startsWith(PATCH_PREFIX.trim())) {
      reason += "Patch text must start with the correct patch prefix.";
    } else if (lines[lines.length - 1] !== PATCH_SUFFIX.trim()) {
      reason += "Patch text must end with the correct patch suffix.";
    }
    throw new DiffError(reason);
  }
  const parser = new Parser(orig, lines);
  parser.index = 1;
  parser.parse();
  return [parser.patch, parser.fuzz];
}
function identify_files_needed(text) {
  const lines = text.trim().split("\n");
  const result = /* @__PURE__ */ new Set();
  for (const line of lines) {
    if (line.startsWith(UPDATE_FILE_PREFIX)) {
      result.add(line.slice(UPDATE_FILE_PREFIX.length));
    }
    if (line.startsWith(DELETE_FILE_PREFIX)) {
      result.add(line.slice(DELETE_FILE_PREFIX.length));
    }
  }
  return [...result];
}
function identify_files_added(text) {
  const lines = text.trim().split("\n");
  const result = /* @__PURE__ */ new Set();
  for (const line of lines) {
    if (line.startsWith(ADD_FILE_PREFIX)) {
      result.add(line.slice(ADD_FILE_PREFIX.length));
    }
  }
  return [...result];
}
function _get_updated_file(text, action, path2) {
  if (action.type !== "update" /* UPDATE */) {
    throw new Error("Expected UPDATE action");
  }
  const origLines = text.split("\n");
  const destLines = [];
  let origIndex = 0;
  for (const chunk of action.chunks) {
    if (chunk.orig_index > origLines.length) {
      throw new DiffError(
        `${path2}: chunk.orig_index ${chunk.orig_index} > len(lines) ${origLines.length}`
      );
    }
    if (origIndex > chunk.orig_index) {
      throw new DiffError(
        `${path2}: orig_index ${origIndex} > chunk.orig_index ${chunk.orig_index}`
      );
    }
    destLines.push(...origLines.slice(origIndex, chunk.orig_index));
    const delta = chunk.orig_index - origIndex;
    origIndex += delta;
    if (chunk.ins_lines.length) {
      for (const l of chunk.ins_lines) {
        destLines.push(l);
      }
    }
    origIndex += chunk.del_lines.length;
  }
  destLines.push(...origLines.slice(origIndex));
  return destLines.join("\n");
}
function patch_to_commit(patch, orig) {
  const commit = { changes: {} };
  for (const [pathKey, action] of Object.entries(patch.actions)) {
    if (action.type === "delete" /* DELETE */) {
      commit.changes[pathKey] = {
        type: "delete" /* DELETE */,
        old_content: orig[pathKey]
      };
    } else if (action.type === "add" /* ADD */) {
      commit.changes[pathKey] = {
        type: "add" /* ADD */,
        new_content: action.new_file ?? ""
      };
    } else if (action.type === "update" /* UPDATE */) {
      const newContent = _get_updated_file(orig[pathKey], action, pathKey);
      commit.changes[pathKey] = {
        type: "update" /* UPDATE */,
        old_content: orig[pathKey],
        new_content: newContent,
        move_path: action.move_path ?? void 0
      };
    }
  }
  return commit;
}
function load_files(paths, openFn) {
  const orig = {};
  for (const p of paths) {
    try {
      orig[p] = openFn(p);
    } catch {
      throw new DiffError(`File not found: ${p}`);
    }
  }
  return orig;
}
function apply_commit(commit, writeFn, removeFn) {
  for (const [p, change] of Object.entries(commit.changes)) {
    if (change.type === "delete" /* DELETE */) {
      removeFn(p);
    } else if (change.type === "add" /* ADD */) {
      writeFn(p, change.new_content ?? "");
    } else if (change.type === "update" /* UPDATE */) {
      if (change.move_path) {
        writeFn(change.move_path, change.new_content ?? "");
        removeFn(p);
      } else {
        writeFn(p, change.new_content ?? "");
      }
    }
  }
}
function process_patch(text, openFn, writeFn, removeFn) {
  if (!text.startsWith(PATCH_PREFIX)) {
    throw new DiffError("Patch must start with *** Begin Patch\\n");
  }
  const paths = identify_files_needed(text);
  const orig = load_files(paths, openFn);
  const [patch, _fuzz] = text_to_patch(text, orig);
  const commit = patch_to_commit(patch, orig);
  apply_commit(commit, writeFn, removeFn);
  return "Done!";
}
function open_file(p) {
  return fs.readFileSync(p, "utf8");
}
function write_file(p, content) {
  if (path.isAbsolute(p)) {
    throw new DiffError("We do not support absolute paths.");
  }
  const parent = path.dirname(p);
  if (parent !== ".") {
    fs.mkdirSync(parent, { recursive: true });
  }
  fs.writeFileSync(p, content, "utf8");
}
function remove_file(p) {
  fs.unlinkSync(p);
}
if (import.meta.url === `file://${process.argv[1]}`) {
  let patchText = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => patchText += chunk);
  process.stdin.on("end", () => {
    if (!patchText) {
      console.error("Please pass patch text through stdin");
      process.exit(1);
    }
    try {
      const result = process_patch(
        patchText,
        open_file,
        write_file,
        remove_file
      );
      console.log(result);
    } catch (err) {
      console.error(err instanceof Error ? err.message : String(err));
      process.exit(1);
    }
  });
}
var applyPatchToolInstructions = `
To edit files, ALWAYS use the \`shell\` tool with \`apply_patch\` CLI.  \`apply_patch\` effectively allows you to execute a diff/patch against a file, but the format of the diff specification is unique to this task, so pay careful attention to these instructions. To use the \`apply_patch\` CLI, you should call the shell tool with the following structure:

\`\`\`bash
{"cmd": ["apply_patch", "<<'EOF'\\n*** Begin Patch\\n[YOUR_PATCH]\\n*** End Patch\\nEOF\\n"], "workdir": "..."}
\`\`\`

Where [YOUR_PATCH] is the actual content of your patch, specified in the following V4A diff format.

*** [ACTION] File: [path/to/file] -> ACTION can be one of Add, Update, or Delete.
For each snippet of code that needs to be changed, repeat the following:
[context_before] -> See below for further instructions on context.
- [old_code] -> Precede the old code with a minus sign.
+ [new_code] -> Precede the new, replacement code with a plus sign.
[context_after] -> See below for further instructions on context.

For instructions on [context_before] and [context_after]:
- By default, show 3 lines of code immediately above and 3 lines immediately below each change. If a change is within 3 lines of a previous change, do NOT duplicate the first change\u2019s [context_after] lines in the second change\u2019s [context_before] lines.
- If 3 lines of context is insufficient to uniquely identify the snippet of code within the file, use the @@ operator to indicate the class or function to which the snippet belongs. For instance, we might have:
@@ class BaseClass
[3 lines of pre-context]
- [old_code]
+ [new_code]
[3 lines of post-context]

- If a code block is repeated so many times in a class or function such that even a single \`@@\` statement and 3 lines of context cannot uniquely identify the snippet of code, you can use multiple \`@@\` statements to jump to the right context. For instance:

@@ class BaseClass
@@ 	def method():
[3 lines of pre-context]
- [old_code]
+ [new_code]
[3 lines of post-context]

Note, then, that we do not use line numbers in this diff format, as the context is enough to uniquely identify code. An example of a message that you might pass as "input" to this function, in order to apply a patch, is shown below.

\`\`\`bash
{"cmd": ["apply_patch", "<<'EOF'\\n*** Begin Patch\\n*** Update File: pygorithm/searching/binary_search.py\\n@@ class BaseClass\\n@@     def search():\\n-        pass\\n+        raise NotImplementedError()\\n@@ class Subclass\\n@@     def search():\\n-        pass\\n+        raise NotImplementedError()\\n*** End Patch\\nEOF\\n"], "workdir": "..."}
\`\`\`

File references can only be relative, NEVER ABSOLUTE. After the apply_patch command is run, it will always say "Done!", regardless of whether the patch was successfully applied or not. However, you can determine if there are issue and errors by looking at any warnings or logging lines printed BEFORE the "Done!" is output.
`;
export {
  ActionType,
  DiffError,
  applyPatchToolInstructions,
  apply_commit,
  assemble_changes,
  identify_files_added,
  identify_files_needed,
  load_files,
  patch_to_commit,
  process_patch,
  text_to_patch
};
