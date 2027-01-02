"""Repository operations used by the native tools inside the task container."""

import ast
import base64
from contextlib import redirect_stdout, redirect_stderr
import fnmatch
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import py_compile


ROOT = Path('/workspace').resolve()
EXCLUDED_DIRS = {'.git', '__pycache__', 'node_modules', '.venv', '.pytest_cache'}


def path_for(value):
    path = (ROOT / value).resolve()
    try:
        relative = path.relative_to(ROOT)
    except ValueError:
        raise ValueError('Path must refer to a workspace file outside .git') from None
    if '.git' in relative.parts:
        raise ValueError('Path must refer to a workspace file outside .git')
    return path


PROJECT_WORKFLOWS = {
    'codex': (('AGENTS.override.md', 'AGENTS.md'), ('.agents/skills',)),
    'pi': (('AGENTS.md', 'CLAUDE.md'), ('.pi/skills', '.agents/skills')),
}


def read_project_blob(path, limit, base):
    """Read a bounded Markdown file from the initial checkout."""
    name = f'{base}:{path}'
    size = subprocess.run(['git', 'cat-file', '-s', name], cwd=ROOT, capture_output=True)
    if size.returncode or not size.stdout.strip().isdigit() or int(size.stdout) > limit:
        return ''
    data = subprocess.run(['git', 'show', name], cwd=ROOT, capture_output=True, check=True).stdout
    return data.decode('utf-8', errors='replace').strip()


def project_workflow(profile, base, include_skill_files=False):
    candidates, directories = PROJECT_WORKFLOWS[profile]
    guidance = {}
    for candidate in candidates:
        text = read_project_blob(candidate, 8192, base)
        if text:
            guidance[candidate] = text
            break
    tracked = subprocess.run(['git', 'ls-tree', '-rz', '--name-only', base, '--', *directories],
                             cwd=ROOT, capture_output=True, check=True)
    skills = []
    skill_files = {}
    for path in tracked.stdout.decode('utf-8', errors='replace').split('\0'):
        if len(skills) >= 16 or len(skill_files) >= 32:
            break
        direct_markdown = any(Path(path).parent.as_posix() == directory for directory in directories)
        if not (path.endswith('/SKILL.md') or include_skill_files and direct_markdown and path.endswith('.md')):
            continue
        text = read_project_blob(path, 16384, base)
        if include_skill_files:
            if text:
                skill_files[path] = text
            continue
        frontmatter = re.match(r'\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)', text, re.S)
        if not frontmatter:
            continue
        description = re.search(r'^description:[ \t]*(\S[^\r\n]*)', frontmatter[1], re.M)
        skills.append({'path': path, 'name': Path(path).parent.name,
                       'description': description[1][:240] if description else ''})
    return {'guidance': guidance, 'skills': skills, **({'skill_files': skill_files} if include_skill_files else {})}


def atomic_write(path, text):
    mode = path.stat().st_mode if path.exists() else 0o644
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.harness-')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='') as output:
            output.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def source_files(path):
    if path.is_file():
        return [path]
    files = []
    for parent, dirs, names in os.walk(path):
        dirs[:] = sorted(name for name in dirs
                         if name not in EXCLUDED_DIRS and not (Path(parent) / name).is_symlink())
        files.extend(Path(parent) / name for name in sorted(names)
                     if not (Path(parent) / name).is_symlink())
    return files


def python_files(path):
    return [file for file in source_files(path) if file.suffix == '.py']


def parse_python(path):
    try:
        return ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    except (UnicodeError, SyntaxError, OSError):
        return None


def symbol_map(path, max_chars):
    rows = []
    for file in python_files(path):
        tree = parse_python(file)
        if tree is None:
            continue
        relative = str(file.relative_to(ROOT))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                signature = node.name
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    try:
                        arguments = ', '.join(ast.unparse(arg) for arg in node.args.args)
                    except (AttributeError, TypeError):
                        arguments = '...'
                    signature += f'({arguments})'
                rows.append(f'{relative}:{node.lineno} {signature}')
    return '\n'.join(rows)[:max_chars]


def code_chunks(path, limit):
    chunks = []
    for file in python_files(path):
        lines = file.read_text(encoding='utf-8', errors='replace').splitlines()
        tree = parse_python(file)
        nodes = [] if tree is None else [
            node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        if nodes:
            for node in nodes:
                start = max(1, node.lineno - 1)
                end = getattr(node, 'end_lineno', node.lineno)
                chunks.append({'path': str(file.relative_to(ROOT)), 'start_line': start,
                               'text': '\n'.join(lines[start - 1:min(end, start + 120)])})
        else:
            for start in range(0, len(lines), 80):
                chunks.append({'path': str(file.relative_to(ROOT)), 'start_line': start + 1,
                               'text': '\n'.join(lines[start:start + 80])})
        if len(chunks) >= limit:
            return chunks[:limit]
    return chunks[:limit]


def matching_lines(path, pattern, glob='*', limit=80):
    expression = re.compile(pattern)
    matches = []
    for file in source_files(path):
        relative = str(file.relative_to(ROOT))
        if not fnmatch.fnmatch(relative, glob) or file.stat().st_size > 512000:
            continue
        try:
            lines = file.read_text(encoding='utf-8').splitlines()
        except (UnicodeError, OSError):
            continue
        for number, line in enumerate(lines, 1):
            if expression.search(line):
                matches.append({'path': relative, 'line': number, 'text': line[:500]})
                if len(matches) >= limit:
                    return matches, True
    return matches, False


def find_definition(path, name, limit):
    rows = []
    escaped = re.escape(name)
    text_pattern = rf'\b(?:def|class|function|const|let|var|export)\s+{escaped}\b|\b{escaped}\s*='
    for file in source_files(path):
        relative = str(file.relative_to(ROOT))
        if file.suffix == '.py':
            tree = parse_python(file)
            if tree is None:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
                    rows.append({'path': relative, 'line': node.lineno, 'name': name,
                                 'kind': type(node).__name__})
        else:
            matches, _ = matching_lines(file, text_pattern, limit=limit)
            rows.extend(matches)
        if len(rows) >= limit:
            break
    return rows[:limit]


def find_callers(path, name, limit):
    rows = []
    for file in python_files(path):
        tree = parse_python(file)
        if tree is None:
            continue
        relative = str(file.relative_to(ROOT))
        lines = file.read_text(encoding='utf-8', errors='replace').splitlines()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            called_name = function.id if isinstance(function, ast.Name) else (
                function.attr if isinstance(function, ast.Attribute) else None)
            if called_name == name:
                rows.append({'path': relative, 'line': node.lineno,
                             'text': lines[node.lineno - 1][:500] if node.lineno <= len(lines) else name})
                if len(rows) >= limit:
                    return rows
    expression = re.compile(rf'\b{re.escape(name)}\s*\(')
    for file in source_files(path):
        if file.suffix not in {'.js', '.ts', '.tsx', '.jsx', '.go', '.rs', '.java'}:
            continue
        try:
            lines = file.read_text(encoding='utf-8').splitlines()
        except (UnicodeError, OSError):
            continue
        relative = str(file.relative_to(ROOT))
        rows.extend({'path': relative, 'line': index, 'text': line[:500]}
                    for index, line in enumerate(lines, 1) if expression.search(line))
        if len(rows) >= limit:
            break
    return rows[:limit]


def find_tests(path, name, limit):
    stem = re.sub(r'[^A-Za-z0-9_]+', '_', name).strip('_')
    patterns = [rf'\btest_[A-Za-z0-9_]*{re.escape(stem)}',
                rf'\b{re.escape(stem)}[A-Za-z0-9_]*_test\b',
                rf'\bdescribe\s*\([^\n]*{re.escape(name)}',
                rf'\b{re.escape(name)}\s*\(']
    matches = []
    for pattern in patterns:
        found, _ = matching_lines(path, pattern, glob='*test*', limit=limit)
        matches.extend(item for item in found if item not in matches)
        if len(matches) >= limit:
            break
    return matches[:limit]


def lint_changed(path):
    if path.suffix != '.py':
        return None
    with tempfile.TemporaryDirectory(prefix='harness-pycompile-') as output_dir:
        destination = Path(output_dir) / 'compiled.pyc'
        try:
            py_compile.compile(str(path), cfile=str(destination), doraise=True)
            return None
        except (py_compile.PyCompileError, OSError) as error:
            return str(error)


def contract_evidence(item):
    requirement = str(item.get('requirement', '')).strip()
    command = str(item.get('command', '')).strip()
    if not requirement or not command:
        return {'status': 'unverified', 'requirement': requirement,
                'reason': 'Requirement or check command is missing.',
                'keywords_searched': item.get('keywords_searched', [])}
    path_value, line, excerpt = item.get('path'), item.get('line'), item.get('excerpt')
    legacy = item.get('legacy', False)
    if not path_value or not isinstance(line, int) or (legacy and not excerpt):
        keywords = item.get('keywords_searched', [])
        if not isinstance(keywords, list) or not keywords:
            return {'status': 'invalid', 'requirement': requirement,
                    'reason': 'Missing evidence and searched keywords.'}
        return {'status': 'unverified', 'requirement': requirement, 'command': command,
                'reason': 'No source evidence was found.', 'keywords_searched': keywords}
    try:
        path = path_for(path_value)
    except (OSError, ValueError) as error:
        return {'status': 'invalid', 'requirement': requirement, 'reason': str(error)}
    relative = str(path.relative_to(ROOT))
    base = item.get('base_revision', 'HEAD')
    if legacy:
        changed = subprocess.run(['git', 'diff', '--name-only', base, '--', relative], cwd=ROOT,
                                 capture_output=True, text=True)
        if changed.returncode != 0:
            return {'status': 'invalid', 'requirement': requirement, 'reason': changed.stderr.strip()}
        if changed.stdout.strip():
            return {'status': 'invalid', 'requirement': requirement, 'path': relative,
                    'reason': 'Evidence file is changed by the current patch.'}
    original = subprocess.run(['git', 'show', f'{base}:{relative}'], cwd=ROOT, capture_output=True)
    if original.returncode != 0:
        return {'status': 'invalid', 'requirement': requirement, 'path': relative,
                'reason': 'Evidence file is absent from the base revision.'}
    lines = original.stdout.decode('utf-8', errors='replace').splitlines()
    if line < 1 or line > len(lines):
        return {'status': 'invalid', 'requirement': requirement, 'path': relative, 'line': line,
                'reason': 'Evidence line is outside the base file.'}
    if legacy and excerpt not in '\n'.join(lines[line - 1:line - 1 + len(excerpt.splitlines())]):
        return {'status': 'invalid', 'requirement': requirement, 'path': relative, 'line': line,
                'reason': 'Quoted excerpt does not match the unchanged base file at the cited line.'}
    return {'status': 'valid', 'requirement': requirement, 'path': relative, 'line': line,
            'excerpt': excerpt if legacy else lines[line - 1], 'command': command}


def truncate(text, limit=32768):
    if len(text) <= limit:
        return text
    return text[:limit * 3 // 4] + '\n[Output truncated]\n' + text[-limit // 4:]


def execute_python(args):
    stdout, stderr = StringIO(), StringIO()
    results = []
    parameters = {
        'read_file': ('path', 'start', 'count'),
        'search_files': ('pattern', 'path', 'glob', 'limit'),
        'replace_text': ('path', 'old_text', 'new_text'),
        'write_file': ('path', 'content', 'expected_content'),
        'shell': ('command', 'timeout'),
        'find_definition': ('name', 'path', 'limit'),
        'find_callers': ('name', 'path', 'limit'),
        'find_tests': ('name', 'path', 'limit'),
    }

    def preload(name):
        def run(*positional, **keywords):
            values = dict(zip(parameters[name], positional))
            if len(positional) > len(parameters[name]) or values.keys() & keywords.keys():
                raise TypeError(f'Invalid positional arguments for {name}')
            values.update(keywords)
            if name == 'shell':
                timeout = max(1, min(int(values.get('timeout', 60)), 120))
                try:
                    call = subprocess.run(['/bin/sh', '-s'], input=values['command'] + '\n',
                                          cwd=ROOT, timeout=timeout, capture_output=True,
                                          text=True, errors='replace')
                    result = {'exitCode': call.returncode, 'stdout': truncate(call.stdout),
                              'stderr': truncate(call.stderr)}
                except subprocess.TimeoutExpired:
                    result = {'exitCode': 124, 'stderr': 'Command timed out.'}
            else:
                values['lint_python'] = args.get('lint_python', False)
                result = operate({'action': name, 'args': values})
            serialized = json.dumps(result, ensure_ascii=False, default=str)
            observation = result if len(serialized) <= 6000 else {'output': truncate(serialized, 6000)}
            results.append({'tool': name, 'result': observation})
            return result
        return run

    scope = {name: preload(name) for name in args['tools'] if name in parameters}
    value = None
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            tree = ast.parse(args['code'], filename='<execute_python>')
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last = tree.body.pop().value
                exec(compile(tree, '<execute_python>', 'exec'), scope)
                value = eval(compile(ast.Expression(last), '<execute_python>', 'eval'), scope)
            else:
                exec(compile(tree, '<execute_python>', 'exec'), scope)
                value = scope.get('result')
    except (Exception, SystemExit) as error:
        stderr.write(''.join(traceback.format_exception_only(type(error), error)))
        failed = True
    else:
        failed = False
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    calls = json.dumps(results[:24], ensure_ascii=False, default=str)
    return {'stdout': truncate(stdout.getvalue(), 7500), 'stderr': truncate(stderr.getvalue(), 7500),
            'return_value': json.loads(encoded) if len(encoded) <= 5000 else truncate(encoded, 5000),
            'results': results[:24] if len(calls) <= 10000 else truncate(calls, 10000), 'exitCode': int(failed)}


def public_interface(args):
    base = args.get('base_revision', 'HEAD')
    tracked = subprocess.run(['git', 'ls-tree', '-r', '--name-only', '-z', base],
                             cwd=ROOT, capture_output=True, check=True).stdout.decode('utf-8', 'replace')
    files = [Path(name) for name in tracked.split('\0') if name]
    words = set(re.findall(r'[a-zA-Z_][a-zA-Z_0-9]{2,}', args.get('task', '').lower()))
    def rank(path):
        tokens = set(re.findall(r'[a-zA-Z_0-9]+', str(path).lower()))
        return (-len(words & tokens), len(path.parts), str(path))

    def original(path):
        return subprocess.run(['git', 'show', f'{base}:{path.as_posix()}'], cwd=ROOT,
                              capture_output=True, check=True).stdout.decode('utf-8', 'replace')

    rows = []
    readmes = sorted((path for path in files if path.name.lower().startswith('readme')), key=rank)
    for path in readmes[:3]:
        rows.append(f'{path} (README)\n{original(path)[:3000]}')
    sources = sorted((path for path in files if path.suffix == '.py'
                      and not any(part in EXCLUDED_DIRS or part in ('test', 'tests') for part in path.parts)
                      and not path.name.startswith('test_')), key=rank)
    for path in sources[:50]:
        try:
            tree = ast.parse(original(path), filename=str(path))
        except SyntaxError:
            continue

        def add_symbols(nodes, prefix=''):
            for node in nodes:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if node.name.startswith('_') and node.name != '__init__':
                    continue
                name = prefix + node.name
                if isinstance(node, ast.ClassDef):
                    signature = f'class {name}'
                else:
                    annotation = f' -> {ast.unparse(node.returns)}' if node.returns else ''
                    signature = f'{name}({ast.unparse(node.args)}){annotation}'
                doc = ast.get_docstring(node) or ''
                rows.append(f'{path}:{node.lineno} {signature}' + (f'\n{doc[:450]}' if doc else ''))
                if isinstance(node, ast.ClassDef):
                    add_symbols(node.body, name + '.')

        add_symbols(tree.body)
        if sum(map(len, rows)) >= 15000:
            break
    return {'text': '\n\n'.join(rows)[:15000]}


def run_on_base(command, timeout, base):
    temporary = Path(tempfile.mkdtemp(prefix='native-base-', dir='/tmp'))
    worktree = temporary / 'workspace'
    try:
        created = subprocess.run(['git', 'worktree', 'add', '--detach', str(worktree), base], cwd=ROOT,
                                 capture_output=True, text=True, timeout=timeout)
        if created.returncode != 0:
            return {'exitCode': created.returncode, 'output': created.stderr[-12000:]}
        try:
            base_command = command.replace('/workspace', str(worktree))
            python_path = os.pathsep.join([str(worktree / 'src'), str(worktree)])
            base_command = base_command.replace('PYTHONPATH=' + str(worktree),
                                                'PYTHONPATH=' + python_path)
            environment = {**os.environ, 'PYTHONPATH': python_path}
            result = subprocess.run(['/bin/sh', '-lc', base_command], cwd=worktree, capture_output=True,
                                    text=True, timeout=timeout, env=environment)
            output = result.stdout + result.stderr
            return {'exitCode': result.returncode, 'output': output[-32768:]}
        except subprocess.TimeoutExpired as error:
            parts = [part.decode('utf-8', errors='replace') if isinstance(part, bytes) else part or ''
                     for part in (error.stdout, error.stderr)]
            return {'exitCode': 124, 'output': ''.join(parts)[-12000:] + '\nBase command timed out.'}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'exitCode': 124, 'output': str(error)}
    finally:
        subprocess.run(['git', 'worktree', 'remove', '--force', str(worktree)], cwd=ROOT,
                       capture_output=True, text=True)
        shutil.rmtree(temporary, ignore_errors=True)


def edit_file(path, new_text, lint_python):
    existed = path.exists()
    original = path.read_text(encoding='utf-8') if existed else None
    atomic_write(path, new_text)
    lint_error = lint_changed(path) if lint_python else None
    if lint_error:
        if existed:
            atomic_write(path, original)
        else:
            path.unlink(missing_ok=True)
        return {'error': lint_error, 'restored': True, 'path': str(path.relative_to(ROOT))}
    return None


def operate(request):
    action, args = request['action'], request['args']
    base = args.get('base_revision', 'HEAD')
    # Byte-level file access for upstream tool implementations that bring their own editing logic.
    if action == 'file_stat':
        path = path_for(args['path'])
        return {'exists': path.exists(), 'file': path.is_file(),
                'readable': os.access(path, os.R_OK), 'writable': os.access(path, os.W_OK)}
    if action == 'file_read':
        path = path_for(args['path'])
        if not path.is_file():
            raise ValueError(f'No such file: {args["path"]}')
        return {'content': base64.b64encode(path.read_bytes()).decode('ascii')}
    if action == 'file_write':
        path = path_for(args['path'])
        atomic_write(path, base64.b64decode(args['content'], validate=True).decode('utf-8'))
        return {'written': str(path.relative_to(ROOT))}
    if action == 'file_remove':
        path = path_for(args['path'])
        if not path.is_file():
            raise ValueError("Expected a workspace file")
        path.unlink()
        return {'removed': str(path.relative_to(ROOT))}
    if action == 'project_workflow':
        return project_workflow(args['profile'], base, args.get('include_skill_files', False))
    if action == 'pi_project_skill':
        text = project_workflow('pi', base, True)['skill_files'].get(args['path'])
        if text is None:
            raise ValueError('Skill is absent from the initial checkout')
        return {'path': args['path'], 'text': text}
    if action == 'project_skill':
        profile = project_workflow(args['profile'], base)
        if not any(skill['path'] == args['path'] for skill in profile['skills']):
            raise ValueError('Skill is absent from the project skill catalogue')
        return {'path': args['path'], 'text': read_project_blob(args['path'], 16384, base)}
    if action == 'codex_memory_summary':
        return {'summary': read_project_blob('.codex/memories/memory_summary.md', 16000, base)}
    if action == 'execute_python':
        return execute_python(args)
    if action == 'public_interface':
        return public_interface(args)
    if action == 'snapshot_check_files':
        files = {}
        for records in args['records'].values():
            for record in records:
                for value in re.findall(r'/tmp/[A-Za-z0-9_./-]+', record.get('command', '')):
                    path = Path(value).resolve()
                    if Path('/tmp') not in path.parents or not path.exists():
                        continue
                    for file in source_files(path):
                        if file.is_file() and not file.is_symlink():
                            files[str(file)] = base64.b64encode(file.read_bytes()).decode('ascii')
        return {'files': [{'path': path, 'content': content, 'encoding': 'base64'}
                          for path, content in files.items()]}
    if action == 'restore_check_files':
        for item in args['files']:
            path = Path(item['path']).resolve()
            if Path('/tmp') not in path.parents:
                raise ValueError('Validation fixtures must remain under /tmp')
            path.parent.mkdir(parents=True, exist_ok=True)
            content = (base64.b64decode(item['content'], validate=True)
                       if item.get('encoding') == 'base64' else item['content'].encode('utf-8'))
            path.write_bytes(content)
        return {'restored': len(args['files'])}
    if action == 'repo_map':
        return {'text': symbol_map(path_for(args.get('path', '.')), min(args.get('max_chars', 8000), 12000))}
    if action == 'code_chunks':
        return {'chunks': code_chunks(path_for(args.get('path', '.')), min(args.get('limit', 1500), 2000))}
    if action == 'find_definition':
        return {'matches': find_definition(path_for(args.get('path', '.')), args['name'],
                                           min(args.get('limit', 30), 100))}
    if action == 'find_callers':
        return {'matches': find_callers(path_for(args.get('path', '.')), args['name'],
                                        min(args.get('limit', 30), 100))}
    if action == 'find_tests':
        return {'matches': find_tests(path_for(args.get('path', '.')), args['name'],
                                      min(args.get('limit', 30), 100))}
    if action == 'contract_evidence':
        return contract_evidence(args)
    if action == 'run_base':
        return run_on_base(args['command'], min(args.get('timeout', 120), 120),
                           args.get('base_revision', 'HEAD'))

    path = path_for(args.get('path', '.'))
    if action == 'read_file':
        lines = path.read_text(encoding='utf-8').splitlines()
        start = args.get('start', 1)
        end = min(len(lines), start + args.get('count', 160) - 1)
        return {'path': str(path.relative_to(ROOT)), 'total_lines': len(lines),
                'text': '\n'.join(f'{index + 1} {lines[index]}'
                                  for index in range(start - 1, end))}
    if action == 'search_files':
        matches, truncated = matching_lines(path, args['pattern'], args.get('glob', '*'),
                                            min(args.get('limit', 80), 100))
        return {'matches': matches, 'truncated': truncated}
    if action == 'replace_text':
        text = path.read_text(encoding='utf-8')
        old = args['old_text']
        count = text.count(old)
        if not old or count != 1:
            raise ValueError(f'old_text must match exactly once, found {count} matches. Re-read the file.')
        updated = text.replace(old, args['new_text'], 1)
        error = edit_file(path, updated, args.get('lint_python', False))
        return error or {'path': str(path.relative_to(ROOT)), 'replacements': 1}
    if action == 'write_file':
        if path.exists():
            current = path.read_text(encoding='utf-8')
            if current != args.get('expected_content'):
                raise ValueError('Existing file differs from expected_content. Re-read before overwriting.')
        error = edit_file(path, args['content'], args.get('lint_python', False))
        return error or {'path': str(path.relative_to(ROOT)), 'characters': len(args['content'])}
    raise ValueError(f'Unknown workspace operation {action}')


if __name__ == '__main__':
    try:
        print(json.dumps(operate(json.load(sys.stdin)), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, re.error) as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        sys.exit(1)
