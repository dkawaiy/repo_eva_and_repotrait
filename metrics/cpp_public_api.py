import json
import re
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from .metric import ClazzDef, FieldDef, FuncDef, is_test_path


_HEADER = {'.h', '.hpp', '.hh', '.hxx', '.ipp'}
_INTERNAL = {'detail', 'details', 'internal', 'impl'}
_PUBLIC_OPERATORS = {'operator+', 'operator-', 'operator*', 'operator/'}


def _read_tags(root, files):
    if not files:
        return []
    command = ['ctags', '--language-force=C++', '--output-format=json',
               '--fields=+aKiSzne', '--sort=no', '-f', '-', '-L', '-']
    completed = subprocess.run(command, cwd=root, input='\n'.join(files) + '\n',
                               encoding='utf-8', errors='replace', capture_output=True, check=True)
    return [record for line in completed.stdout.splitlines()
            if (record := json.loads(line)).get('_type') == 'tag' and 'line' in record]


def enrich_public_headers(ctx):
    """Use header declarations to supplement scoped C++ entities missed by Joern."""
    root = Path(ctx.resource_path).resolve()
    headers = [p.relative_to(root).as_posix() for p in root.rglob('*')
               if p.suffix.lower() in _HEADER and p.is_file() and not p.is_symlink()
               and '\n' not in p.name and '\r' not in p.name
               and not is_test_path(p.relative_to(root).as_posix())]
    if not headers:
        return
    try:
        records = _read_tags(root, headers)
    except (FileNotFoundError, subprocess.CalledProcessError):
        return

    files = {}

    def lines(file):
        if file not in files:
            files[file] = (root / file).read_text(encoding='utf-8', errors='replace').splitlines()
        return files[file]

    def text(record, cap=None):
        content = lines(record['path'])
        start = record['line'] - 1
        end = record.get('end', start + 1)
        if cap:
            end = min(end, start + cap)
        return '\n'.join(content[start:end])

    def owner(record):
        return record.get('scope', '')

    def qualified(record):
        return '::'.join(filter(None, (owner(record), record['name'])))

    def internal(record):
        segments = set(Path(record['path']).parts) | set(owner(record).split('::'))
        return bool(segments & _INTERNAL)

    # Older ctags can lose an entire header after an unsupported template.
    # Retry from the named public definition while preserving original line numbers.
    defined = {(r['path'], r['name']) for r in records if r['kind'] in {'class', 'struct'} and r.get('end')}
    for file in headers:
        basename = Path(file).stem
        if (file, basename) in defined or set(Path(file).parts) & _INTERNAL:
            continue
        declaration = re.compile(r'^\s*(?:class|struct)\s+(?:[A-Z0-9_]+\s+)*' + re.escape(basename) + r'\b')
        source = lines(file)
        start = None
        for i, line in enumerate(source):
            if not declaration.match(line):
                continue
            window = '\n'.join(source[i:min(len(source), i + 6)])
            brace_pos = window.find('{')
            semi_pos = window.find(';')
            if brace_pos != -1 and (semi_pos == -1 or brace_pos < semi_pos):
                start = i
                break
        if start is None:
            continue
        with tempfile.TemporaryDirectory(prefix='cpp-header-') as folder:
            scratch = Path(folder, 'header.hpp')
            scratch.write_text('\n' * start + '\n'.join(source[start:]) + '\n', encoding='utf-8')
            try:
                recovered = _read_tags(folder, [scratch.name])
            except subprocess.CalledProcessError:
                continue
        prefix = '\n'.join(source[:start])
        prefix = re.sub(r'''//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', '', prefix, flags=re.X)
        enclosing = []
        pattern = r'\bnamespace\s+([A-Za-z_]\w*(?:\s*::\s*[A-Za-z_]\w*)*)\s*\{|[{}]'
        for match in re.finditer(pattern, prefix):
            if match[0] == '}':
                if enclosing:
                    enclosing.pop()
            else:
                enclosing.append(re.sub(r'\s+', '', match[1] or ''))
        namespace = '::'.join(filter(None, enclosing))
        for item in recovered:
            item['path'] = file
            if item['name'] != basename and owner(item).split('::', 1)[0] != basename:
                continue
            if namespace:
                if owner(item):
                    item['scope'] = namespace + '::' + owner(item)
                else:
                    item['scope'] = namespace
                    item['scopeKind'] = 'namespace'
            records.append(item)

    records = list({(r['path'], r['name'], owner(r), r['line'], r['kind']): r for r in records}.values())
    types = {qualified(r): r for r in records
             if r['kind'] in {'class', 'struct'} and r.get('end')
             and r.get('scopeKind') in {None, 'namespace'} and not internal(r)}
    known_types = {(c.filename, c.name): c for c in ctx.clazz_iter()}
    known_functions = defaultdict(list)
    for function in ctx.func_iter():
        known_functions[function.filename, function.name.replace('operator ', 'operator')].append(function)
    members = defaultdict(dict)
    added_families = set()

    def add_function(file, name, scope, arguments, body):
        arguments = arguments or '()'
        signature = f'{file}#{scope}::{name}{arguments}' if scope else f'{file}#{name}{arguments}'
        existing = ctx.func(signature)
        if existing:
            return existing
        params = [FieldDef(name='this', signature=scope)] if scope else []
        node = FuncDef(name=name, signature=signature, filename=file, code=body, params=params)
        ctx.callgraph.add_node(signature, attr=node)
        return node

    for r in records:
        if r['kind'] != 'function' or not r.get('end'):
            continue
        scope = owner(r)
        name = r['name'].replace('operator ', 'operator')
        class_method = scope in types and r.get('access') == 'public'
        free_operator = r.get('scopeKind') in {None, 'namespace'} and name in _PUBLIC_OPERATORS
        if not class_method and not free_operator:
            continue
        body = text(r)
        if not body.strip():
            continue
        file = r['path']
        initial = body.splitlines()[0].strip()
        arguments = r.get('signature', '()')
        # Keep the source-defined operator variants for distinct operand types and
        # for expressions with different template modes in separate headers.
        operands = ()
        if free_operator:
            parts, start, depth = [], 1, 0
            for i, character in enumerate(arguments[1:], 1):
                if character in ',)' and depth == 0:
                    part = re.sub(r'^\s*(?:(?:const|volatile)\s+)*', '', arguments[start:i])
                    if part:
                        operand = re.match(r'[A-Za-z_]\w*(?:::\w+)*', part)
                        parts.append(operand[0] if operand else part)
                    start = i+1
                    if character == ')':
                        break
                elif character in '(<[{':
                    depth += 1
                elif character in ')>]}':
                    depth = max(0, depth-1)
            operands = tuple(parts)
        family = (file if free_operator or not scope else '', scope, name, operands)
        existing = next((f for f in known_functions[file, name] if initial
                         and initial in {line.strip() for line in f.code.splitlines()}), None)
        if existing:
            function = existing
        elif family in added_families:
            continue
        else:
            function = add_function(file, name, scope, arguments, body)
            added_families.add(family)
        if class_method:
            members[scope][r['name'], r.get('signature', '()')] = (r, function)

    for scope, r in types.items():
        header_window = text(r, cap=6)
        declaration = header_window.split('{', 1)[0]
        base = re.search(r':\s*public\s+([A-Za-z_][\w:]*)', declaration)
        if base:
            base_name = base[1]
            enclosing = owner(r)
            base_scope = base_name if '::' in base_name or not enclosing else enclosing + '::' + base_name
            own_names = {name for name, _ in members[scope]}
            inherited_names = set()
            for (name, arguments), (origin, function) in members.get(base_scope, {}).items():
                if (name in own_names or name in inherited_names
                        or name in {base_name.split('::')[-1], '~' + base_name.split('::')[-1]}):
                    continue
                body = '// Public inheritance: ' + declaration.strip() + '\n' + text(origin)
                inherited = add_function(origin['path'], function.name, scope, arguments, body)
                members[scope][name, arguments] = (origin, inherited)
                inherited_names.add(name)

        file, name = r['path'], r['name']
        existing = known_types.get((file, name))
        related = [f for _, f in members[scope].values()]
        if existing:
            signatures = {f.signature for f in existing.functions}
            existing.functions.extend(f for f in related if f.signature not in signatures)
        else:
            signature = f'{file}::{scope}'
            ctx.clazz_callgraph.add_node(signature, attr=ClazzDef(
                signature=signature, name=name, filename=file, code='// Declared as ' + scope + '\n' + text(r, cap=70),
                fields=[], functions=related))

    for r in records:
        if (r['kind'] != 'typedef' or r.get('scopeKind') not in {None, 'namespace'} or internal(r)
                or not r.get('typeref','').startswith('typename:')):
            continue
        declaration = text(r)
        target = re.match(r'^\s*using\s+\w+\s*=\s*([A-Za-z_]\w*(?:::\w+)*)\s*<', declaration)
        if not target:
            continue
        target_name = target[1]
        scope = owner(r)
        target_scope = target_name if '::' in target_name or not scope else scope + '::' + target_name
        if target_scope not in types:
            continue
        file, name = r['path'], r['name']
        # Record the actual alias. A concrete specialization uses constructors
        # of its template; an alias declaration that itself contains parameters
        # is kept out of this augmentation.
        before = lines(file)[max(0, r['line'] - 2):r['line'] - 1]
        if any(re.search(r'\btemplate\s*<', line) for line in before):
            continue
        signature = f'{file}::{qualified(r)}'
        candidates = [(entry, f) for (n, _), (entry, f) in members[target_scope].items()
                      if n == target_name.split('::')[-1]]
        chosen = sorted(candidates, key=lambda pair: (pair[0]['line'], pair[0]['path']))[:3]
        template_functions = [function for _, function in members[target_scope].values()]
        alias_constructor = []
        if chosen:
            source = '\n\n'.join(text(entry) for entry, _ in chosen)
            alias_constructor.append(add_function(file, name, scope, '()',
                                                  declaration + '\n// Underlying constructors:\n' + source))
        if (file, name) not in known_types:
            ctx.clazz_callgraph.add_node(signature, attr=ClazzDef(
                signature=signature, name=name, filename=file, code=declaration,
                fields=[], functions=alias_constructor + template_functions[:12]))
