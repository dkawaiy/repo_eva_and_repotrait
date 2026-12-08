"""Minimal hybrid multi-language parser built on top of existing single-language parsers."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import networkx as nx
from loguru import logger

from utils import LangEnum, remove_cycle
from .arkts_parse import arktsParser
from .js_parser import JSlangParser
from .metric import ClazzDef, EvaContext, FuncDef, Metric, is_test_path
from .parser import CParser
from .rs_parser import RustParser
from .ts_parser import TSAnalyzer

_SKIP_DIRS = {
    '.git', 'node_modules', 'hvigor', 'build', 'dist', 'out', 'target',
    'cmake', 'scripts', 'tools', 'docs', 'doc', 'appscope', 'screenshot',
    'screenshots', 'preview', 'third_party', '3rdparty', 'vendor',
}
_BUILD_OR_CONFIG_RE = re.compile(
    r'(?:^hvigorfile\.(?:ts|js)$|^hvigor-wrapper\.js$|^build\.rs$|\.config\.(?:ts|tsx|js|mjs|cjs)$|\.min\.js$|\.bundle\.js$)',
    re.IGNORECASE,
)
_JS_SUFFIXES = ('.js', '.jsx', '.mjs', '.cjs')
_TS_SUFFIXES = ('.ts', '.tsx')
_ETS_SUFFIXES = ('.ets',)
_CPP_IMPL_SUFFIXES = ('.c', '.cc', '.cpp', '.cxx')
_CPP_HEADER_SUFFIXES = ('.h', '.hh', '.hpp', '.hxx')


def _norm_rel(path: str) -> str:
    if not path:
        return ''
    norm = os.path.normpath(path.replace('\\', '/')).replace('\\', '/')
    while norm.startswith('./'):
        norm = norm[2:]
    return norm.lstrip('/')


def _is_skipped_dir(dirname: str) -> bool:
    return dirname.startswith('.') or dirname.lower() in _SKIP_DIRS


def _scan_repo_files(resource_path: str) -> Dict[str, List[str]]:
    """Collect non-test, non-build source files grouped by language family."""
    found: Dict[str, List[str]] = {
        'arkts': [],
        'ts': [],
        'ts_dts': [],
        'js': [],
        'rs': [],
        'rs_crates': [],
        'cpp': [],
        'cpp_headers': [],
    }
    cargo_dirs: Set[str] = set()
    for root, dirs, files in os.walk(resource_path):
        rel_root = os.path.relpath(root, resource_path)
        rel_root = '' if rel_root == '.' else _norm_rel(rel_root)
        dirs[:] = sorted(
            d for d in dirs
            if not _is_skipped_dir(d) and not is_test_path(f'{rel_root}/{d}/placeholder.txt' if rel_root else f'{d}/placeholder.txt')
        )
        for name in sorted(files):
            rel = f'{rel_root}/{name}' if rel_root else name
            lower = name.lower()
            if lower == 'cargo.toml':
                cargo_dirs.add(rel_root)
                continue
            if is_test_path(rel) or _BUILD_OR_CONFIG_RE.search(lower):
                continue
            if lower.endswith('.d.ts'):
                found['ts_dts'].append(rel)
                continue
            if lower.endswith(_ETS_SUFFIXES):
                found['arkts'].append(rel)
            elif lower.endswith(_TS_SUFFIXES):
                found['ts'].append(rel)
            elif lower.endswith(_JS_SUFFIXES):
                found['js'].append(rel)
            elif lower.endswith('.rs'):
                found['rs'].append(rel)
            elif lower.endswith(_CPP_IMPL_SUFFIXES):
                found['cpp'].append(rel)
            elif lower.endswith(_CPP_HEADER_SUFFIXES):
                found['cpp_headers'].append(rel)

    # Keep Cargo.toml directories that actually contain at least one non-test .rs implementation file.
    rs_set = found['rs']
    active_crates = []
    for crate_dir in sorted(cargo_dirs, key=lambda p: (p.count('/'), p)):
        prefix = f'{crate_dir}/' if crate_dir else ''
        if any(f.startswith(prefix) for f in rs_set):
            # Avoid adding nested member crate if its parent workspace/crate is already scheduled.
            if not any(
                (parent == '' or crate_dir.startswith(parent + '/'))
                for parent in active_crates
            ):
                active_crates.append(crate_dir)
    found['rs_crates'] = active_crates
    return found


def detect_hybrid_plan(
    resource_path: str,
    primary_lang: LangEnum,
    explicit_langs: Optional[List[LangEnum]] = None,
    auto_detect: bool = False,
) -> List[Tuple[LangEnum, str]]:
    """Build an ordered list of (language, subdir_rel) sub-parser tasks.

    Behavior:
    - When explicit_langs contains >= 2 distinct languages, strictly schedule ONLY
      those requested languages in caller order (never auto-adding unrequested
      languages).
    - When only 1 language is requested and auto_detect is False (default), return
      [(primary_lang, '')] so callers stay on the exact single-language fast path.
    - When only 1 language is requested and auto_detect is True, discover secondary
      mixed-stack languages present in the repository.
    """
    req_langs: List[LangEnum] = []
    seen_cli: Set[str] = set()
    for item in (explicit_langs if explicit_langs else [primary_lang]):
        if item.cli not in seen_cli:
            seen_cli.add(item.cli)
            req_langs.append(item)
    primary = req_langs[0]

    # Single-language deterministic fast path (default when auto_detect=False).
    if len(req_langs) == 1 and not auto_detect:
        return [(primary, '')]

    files = _scan_repo_files(resource_path)
    plan: List[Tuple[LangEnum, str]] = []
    seen: Set[Tuple[str, str]] = set()

    def add(lang: LangEnum, subdir: str = ''):
        norm_sub = _norm_rel(subdir)
        key = (lang.cli, norm_sub)
        if key not in seen:
            seen.add(key)
            plan.append((lang, norm_sub))

    # Strict multi-language execution: scan ONLY the explicitly requested languages.
    if len(req_langs) >= 2:
        for req_lang in req_langs:
            if req_lang == LangEnum.rust:
                if files['rs_crates']:
                    for crate_dir in files['rs_crates']:
                        add(LangEnum.rust, crate_dir)
                elif files['rs']:
                    add(LangEnum.rust, '')
                else:
                    logger.warning(f'[HybridParser] requested Rust but no .rs/Cargo.toml found in {resource_path}; skipping')
            elif req_lang == LangEnum.javascript:
                if files['js']:
                    add(LangEnum.javascript, '')
                else:
                    logger.warning(f'[HybridParser] requested JavaScript but no JS source files found in {resource_path}; skipping')
            elif req_lang == LangEnum.arkts:
                if files['arkts'] or files['ts']:
                    add(LangEnum.arkts, '')
                else:
                    logger.warning(f'[HybridParser] requested ArkTS but no .ets/.ts source files found in {resource_path}; skipping')
            elif req_lang == LangEnum.typescript:
                if files['ts'] or files['ts_dts']:
                    add(LangEnum.typescript, '')
                else:
                    logger.warning(f'[HybridParser] requested TypeScript but no .ts/.d.ts files found in {resource_path}; skipping')
            elif req_lang == LangEnum.cpp:
                if files['cpp'] or files['cpp_headers']:
                    add(LangEnum.cpp, '')
                else:
                    logger.warning(f'[HybridParser] requested C/C++ but no C/C++ source/header files found in {resource_path}; skipping')
            else:
                add(req_lang, '')
        return plan or [(primary, '')]

    # Single-language with auto_detect=True: discover mixed-stack languages automatically.
    # 1. Primary language first.
    if primary == LangEnum.rust and files['rs_crates']:
        for crate_dir in files['rs_crates']:
            add(LangEnum.rust, crate_dir)
    else:
        add(primary, '')

    # 2. Secondary Rust crates (e.g., ArkTS/TS/JS + Rust NAPI in library/src/main/rust).
    if primary != LangEnum.rust and files['rs_crates']:
        for crate_dir in files['rs_crates']:
            add(LangEnum.rust, crate_dir)

    # 3. Secondary JS implementation alongside ArkTS or TS (e.g., lottie library/src/main/js, xml_js src/main/ets/*.js).
    if primary in (LangEnum.arkts, LangEnum.typescript) and files['js']:
        add(LangEnum.javascript, '')

    # 4. Secondary ArkTS alongside TS or JS.
    if primary in (LangEnum.typescript, LangEnum.javascript) and files['arkts']:
        add(LangEnum.arkts, '')

    # 5. Secondary C/C++ implementation alongside ArkTS/TS/JS/Rust (e.g., NAPI native bindings).
    # Guard against massive vendored C++ trees unless C/C++ is already primary.
    if primary != LangEnum.cpp and 0 < len(files['cpp']) <= 150:
        add(LangEnum.cpp, '')

    return plan


def _create_filtered_mirror(resource_path: str, mirror_dir: str, rel_files: List[str]) -> str:
    """Create a clean copy view containing only target language files (avoids JVM symlink skips)."""
    import shutil
    if os.path.exists(mirror_dir):
        shutil.rmtree(mirror_dir, ignore_errors=True)
    os.makedirs(mirror_dir, exist_ok=True)
    # Include root package.json if present so js_public_api.cjs can inspect entry points.
    extra = ['package.json'] if os.path.isfile(os.path.join(resource_path, 'package.json')) else []
    for rel in list(dict.fromkeys(rel_files + extra)):
        src = os.path.abspath(os.path.join(resource_path, rel))
        if not os.path.isfile(src):
            continue
        dst = os.path.join(mirror_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):
            shutil.copy2(src, dst)
    return mirror_dir


def _simple_symbol_name(name: str) -> str:
    s = (name or '').strip()
    if '::' in s:
        s = s.rsplit('::', 1)[-1]
    if ':' in s:
        s = s.rsplit(':', 1)[-1]
    if '(' in s:
        s = s.split('(', 1)[0]
    if '.' in s:
        s = s.rsplit('.', 1)[-1]
    return s.strip()


def _is_ts_placeholder_node(filename: str, name: str, signature: str) -> bool:
    norm = _norm_rel(filename)
    return norm == 'default.ts' or signature in ('default.TestClass', 'default.ts.defaultFunction') or name == 'TestClass' and norm == 'default.ts'


def _run_single_parser(lang: LangEnum, sub_ctx: EvaContext):
    if lang == LangEnum.cpp:
        CParser().eva(sub_ctx)
    elif lang == LangEnum.javascript:
        JSlangParser().eva(sub_ctx)
    elif lang == LangEnum.rust:
        RustParser().eva(sub_ctx)
    elif lang == LangEnum.arkts:
        arktsParser().eva(sub_ctx)
    elif lang == LangEnum.typescript:
        TSAnalyzer().eva(sub_ctx)
    else:
        raise NotImplementedError(f'{lang} not supported')


class HybridParser(Metric):
    """Run multiple language sub-parsers serially into isolated output dirs and merge graphs."""

    def __init__(self, plan: Optional[List[Tuple[LangEnum, str]]] = None):
        self.plan = plan

    def eva(self, ctx: EvaContext):
        plan = self.plan or detect_hybrid_plan(
            ctx.resource_path,
            ctx.lang,
            explicit_langs=getattr(ctx, 'langs', None),
            auto_detect=False,
        )
        if len(plan) == 1 and plan[0] == (ctx.lang, ''):
            _run_single_parser(ctx.lang, ctx)
            for node in ctx.func_iter():
                node.lang = ctx.lang
            for node in ctx.clazz_iter():
                node.lang = ctx.lang
            ctx.detected_langs = [ctx.lang]
            return

        files = _scan_repo_files(ctx.resource_path)
        merged_funcs = nx.DiGraph()
        merged_classes = nx.DiGraph()
        seen_func_keys: Set[Tuple[str, str]] = set()
        seen_class_keys: Set[Tuple[str, str]] = set()
        executed_langs: List[LangEnum] = []

        logger.info(f'[HybridParser] plan for {ctx.repo}: {[(l.render, d or ".") for l, d in plan]}')

        for idx, (sub_lang, sub_rel) in enumerate(plan):
            sub_output = os.path.join(ctx.output_path, f'hybrid_{idx}_{sub_lang.cli}')
            os.makedirs(sub_output, exist_ok=True)
            rel_prefix = sub_rel

            # Reuse pre-computed top-level ArkTS analysis if the caller already ran ArkAnalyzer.
            if (sub_lang == LangEnum.arkts and not sub_rel
                    and os.path.isfile(os.path.join(ctx.output_path, 'methods.jsonl'))
                    and os.path.isfile(os.path.join(ctx.output_path, 'classes.jsonl'))):
                sub_output = ctx.output_path
                sub_resource = ctx.resource_path
            elif sub_lang == LangEnum.javascript and not sub_rel and len(plan) > 1:
                if not files['js']:
                    logger.warning(f'[HybridParser] no JavaScript source files found in {ctx.resource_path}; skipping')
                    continue
                # Mirror only JS files so Joern importCode() always picks JSSRC cleanly
                # and preserves exact repo-root-relative filenames.
                sub_resource = _create_filtered_mirror(
                    ctx.resource_path,
                    os.path.join(sub_output, '_js_view'),
                    files['js'],
                )
            elif sub_rel:
                sub_resource = os.path.join(ctx.resource_path, sub_rel)
            else:
                sub_resource = ctx.resource_path

            sub_ctx = EvaContext(
                repo=ctx.repo,
                lang=sub_lang,
                doc_path=ctx.doc_path,
                resource_path=sub_resource,
                output_path=sub_output,
            )

            try:
                _run_single_parser(sub_lang, sub_ctx)
            except Exception as exc:
                logger.warning(
                    f'[HybridParser] sub-parser {sub_lang.render} ({sub_rel or "."}) failed: '
                    f'{type(exc).__name__}: {exc}'
                )
                continue

            sub_func_count = 0
            sub_class_count = 0
            key_map: Dict[str, str] = {}

            if sub_ctx.callgraph is not None:
                for orig_sig, data in sub_ctx.callgraph.nodes(data=True):
                    func: FuncDef = data['attr']
                    norm_fn = _norm_rel(func.filename)
                    if rel_prefix and norm_fn and not norm_fn.startswith(rel_prefix + '/'):
                        norm_fn = _norm_rel(f'{rel_prefix}/{norm_fn}')
                    if sub_lang == LangEnum.typescript and _is_ts_placeholder_node(norm_fn, func.name, orig_sig):
                        continue
                    dedup_key = (norm_fn, _simple_symbol_name(func.name or orig_sig))
                    if dedup_key in seen_func_keys and dedup_key[0] and dedup_key[1]:
                        continue

                    target_sig = orig_sig
                    if target_sig in merged_funcs:
                        target_sig = f'[{sub_lang.cli}] {orig_sig}'
                        if target_sig in merged_funcs:
                            continue

                    func.filename = norm_fn
                    func.signature = target_sig
                    func.lang = sub_lang
                    merged_funcs.add_node(target_sig, attr=func)
                    key_map[orig_sig] = target_sig
                    if dedup_key[0] and dedup_key[1]:
                        seen_func_keys.add(dedup_key)
                    sub_func_count += 1

                for u, v in sub_ctx.callgraph.edges():
                    if u in key_map and v in key_map and key_map[u] != key_map[v]:
                        merged_funcs.add_edge(key_map[u], key_map[v])

            class_key_map: Dict[str, str] = {}
            if sub_ctx.clazz_callgraph is not None:
                for orig_sig, data in sub_ctx.clazz_callgraph.nodes(data=True):
                    clazz: ClazzDef = data['attr']
                    norm_fn = _norm_rel(clazz.filename)
                    if rel_prefix and norm_fn and not norm_fn.startswith(rel_prefix + '/'):
                        norm_fn = _norm_rel(f'{rel_prefix}/{norm_fn}')
                    if sub_lang == LangEnum.typescript and _is_ts_placeholder_node(norm_fn, clazz.name, orig_sig):
                        continue
                    dedup_key = (norm_fn, _simple_symbol_name(clazz.name or orig_sig))
                    if dedup_key in seen_class_keys and dedup_key[0] and dedup_key[1]:
                        continue

                    target_sig = orig_sig
                    if target_sig in merged_classes:
                        target_sig = f'[{sub_lang.cli}] {orig_sig}'
                        if target_sig in merged_classes:
                            continue

                    clazz.filename = norm_fn
                    clazz.signature = target_sig
                    clazz.lang = sub_lang
                    # Rebind methods to merged FuncDef instances where mapped
                    rebound_funcs = []
                    for m in (clazz.functions or []):
                        mapped_sig = key_map.get(m.signature, m.signature)
                        if mapped_sig in merged_funcs:
                            rebound_funcs.append(merged_funcs.nodes[mapped_sig]['attr'])
                    clazz.functions = rebound_funcs
                    merged_classes.add_node(target_sig, attr=clazz)
                    class_key_map[orig_sig] = target_sig
                    if dedup_key[0] and dedup_key[1]:
                        seen_class_keys.add(dedup_key)
                    sub_class_count += 1

                for u, v, edge_data in sub_ctx.clazz_callgraph.edges(data=True):
                    if u in class_key_map and v in class_key_map and class_key_map[u] != class_key_map[v]:
                        merged_classes.add_edge(class_key_map[u], class_key_map[v], **edge_data)

            # Propagate Rust project metadata onto main ctx if RustParser produced it.
            if sub_lang == LangEnum.rust:
                for attr_name in ('rust_project_info', 'rust_workspace_info'):
                    if hasattr(sub_ctx, attr_name) and not hasattr(ctx, attr_name):
                        setattr(ctx, attr_name, getattr(sub_ctx, attr_name))

            logger.info(
                f'[HybridParser] merged {sub_lang.render} ({sub_rel or "."}): '
                f'+{sub_func_count} functions, +{sub_class_count} classes'
            )
            if (sub_func_count > 0 or sub_class_count > 0) and sub_lang not in executed_langs:
                executed_langs.append(sub_lang)

        ctx.callgraph = remove_cycle(merged_funcs)
        ctx.clazz_callgraph = merged_classes
        ctx.detected_langs = executed_langs or [ctx.lang]
        logger.info(
            f'[HybridParser] total merged callgraph: {len(ctx.callgraph.nodes)} functions '
            f'({len(ctx.api_iter())} visible), {len(ctx.clazz_callgraph.nodes)} classes, '
            f'langs={[l.render for l in ctx.detected_langs]}'
        )
