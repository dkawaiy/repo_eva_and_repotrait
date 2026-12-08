"""Verification tests for multi-language hybrid API schema and accuracy improvements."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import networkx as nx
from pydantic import ValidationError

from api.vo import EvaResult, RATask
from api_r.vo import AutoProfileTaskRequest
from metrics.cpp_public_api import enrich_public_headers
from metrics.doc import ModuleDoc
from metrics.hybrid_parser import detect_hybrid_plan
from metrics.metric import EvaContext, FuncDef
from metrics.repo import _build_repo_modules_context, _build_repo_modules_overview
from utils import LangEnum, languages_cache_key, normalize_languages


class TestLanguageNormalization(unittest.TestCase):
    def test_aliases_and_dedup(self):
        langs = normalize_languages(language=['arkts', 'rs', 'ArkTS', 'Rust'])
        self.assertEqual([l.render for l in langs], ['ArkTS', 'Rust'])
        self.assertEqual(LangEnum.from_any('cpp'), LangEnum.cpp)
        self.assertEqual(LangEnum.from_any('C/C++'), LangEnum.cpp)
        self.assertEqual(LangEnum.from_any('ets'), LangEnum.arkts)
        self.assertEqual(LangEnum.from_any('js'), LangEnum.javascript)
        self.assertEqual(LangEnum.from_any('TS'), LangEnum.typescript)

    def test_empty_and_invalid_rejected(self):
        for bad in ([], '', '   ', 'Java', ['ArkTS', 'Python']):
            with self.assertRaises(ValueError):
                normalize_languages(language=bad)
        with self.assertRaises(ValueError):
            normalize_languages(language='ArkTS', languages=[])

    def test_cache_key_isolation(self):
        self.assertEqual(languages_cache_key([LangEnum.arkts], auto_detect_hybrid=False), 'ArkTS')
        self.assertEqual(languages_cache_key([LangEnum.arkts], auto_detect_hybrid=True), 'ArkTS+auto')
        self.assertEqual(languages_cache_key([LangEnum.arkts, LangEnum.rust]), 'ArkTS+Rust')
        self.assertNotEqual(
            languages_cache_key([LangEnum.arkts]),
            languages_cache_key([LangEnum.arkts, LangEnum.rust]),
        )


class TestApiSchemas(unittest.TestCase):
    def test_auto_profile_task_request_shapes(self):
        payload = {
            'id': 'prof_1',
            'domain_model': {'name': '压缩算法', 'version': '1.0.0', 'features': []},
            'repo_urls': [
                ['https://example.com/a.zip', ['arkts', 'rs', 'ArkTS']],
                ['https://example.com/b.zip', 'JavaScript'],
                ['https://example.com/c.zip', ['ts']],
                {'url': 'https://example.com/d.zip', 'languages': ['ArkTS', 'C++']},
            ],
        }
        req = AutoProfileTaskRequest.model_validate_json(json.dumps(payload))
        self.assertFalse(req.auto_detect_hybrid)
        self.assertEqual(req.repo_urls[0], ('https://example.com/a.zip', ['ArkTS', 'Rust']))
        self.assertEqual(req.repo_urls[1], ('https://example.com/b.zip', 'JavaScript'))
        self.assertEqual(req.repo_urls[2], ('https://example.com/c.zip', ['TypeScript']))
        self.assertEqual(req.repo_urls[3], ('https://example.com/d.zip', ['ArkTS', 'C/C++']))

    def test_auto_profile_task_request_rejects_invalid(self):
        base = {'id': 'prof_bad', 'domain_model': {'name': 'x', 'version': '', 'features': []}}
        for bad_repos in (
            [],
            [['https://example.com/a.zip', []]],
            [['https://example.com/a.zip', 'Java']],
            [['https://example.com/a.zip', ['ArkTS', 'Unknown']]],
            [['', 'ArkTS']],
        ):
            with self.assertRaises(ValidationError):
                AutoProfileTaskRequest.model_validate({**base, 'repo_urls': bad_repos})

    def test_ra_task_shapes_and_validation(self):
        t1 = RATask(id='1', repo='file:///a.zip', callback='http://cb', language='ArkTS')
        self.assertFalse(t1.auto_detect_hybrid)
        self.assertEqual(t1.resolved_languages(), [LangEnum.arkts])

        t2 = RATask(id='2', repo='file:///a.zip', callback='http://cb', language=['arkts', 'rs'])
        self.assertEqual(t2.language, ['ArkTS', 'Rust'])
        self.assertEqual(t2.resolved_languages(), [LangEnum.arkts, LangEnum.rust])

        t3 = RATask(id='3', repo='file:///a.zip', callback='http://cb', languages=['ArkTS', 'js'])
        self.assertEqual(t3.languages, ['ArkTS', 'JavaScript'])
        self.assertEqual(t3.resolved_languages(), [LangEnum.arkts, LangEnum.javascript])

        for kwargs in (
            {'language': []},
            {'languages': []},
            {'language': 'Java'},
            {'languages': ['ArkTS', 'Python']},
        ):
            with self.assertRaises(ValidationError):
                RATask(id='bad', repo='file:///a.zip', callback='http://cb', **kwargs)

    def test_eva_result_optional_language_metadata(self):
        res = EvaResult(
            functions=[], classes=[], modules=[], repo=[],
            languages=['ArkTS', 'Rust'], detected_languages=['ArkTS', 'Rust'],
        )
        dumped = res.model_dump()
        self.assertEqual(dumped['languages'], ['ArkTS', 'Rust'])
        self.assertEqual(dumped['detected_languages'], ['ArkTS', 'Rust'])


class TestHybridPlanScoping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'entry' / 'src' / 'main' / 'ets').mkdir(parents=True)
        (root / 'entry' / 'src' / 'main' / 'ets' / 'Index.ets').write_text('export class Demo {}', encoding='utf-8')
        (root / 'library' / 'src' / 'main' / 'rust' / 'src').mkdir(parents=True)
        (root / 'library' / 'src' / 'main' / 'rust' / 'Cargo.toml').write_text('[package]\nname="x"\n', encoding='utf-8')
        (root / 'library' / 'src' / 'main' / 'rust' / 'src' / 'lib.rs').write_text('pub fn gzip() {}', encoding='utf-8')
        (root / 'library' / 'src' / 'main' / 'js').mkdir(parents=True)
        (root / 'library' / 'src' / 'main' / 'js' / 'core.js').write_text('function play() {}', encoding='utf-8')
        (root / 'library' / 'src' / 'main' / 'cpp').mkdir(parents=True)
        (root / 'library' / 'src' / 'main' / 'cpp' / 'native.cpp').write_text('int native_fn() { return 0; }', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_lang_default_no_auto_detect(self):
        plan = detect_hybrid_plan(self.tmp.name, LangEnum.arkts, explicit_langs=[LangEnum.arkts], auto_detect=False)
        self.assertEqual(plan, [(LangEnum.arkts, '')])

    def test_single_lang_with_auto_detect(self):
        plan = detect_hybrid_plan(self.tmp.name, LangEnum.arkts, explicit_langs=[LangEnum.arkts], auto_detect=True)
        langs = [l for l, _ in plan]
        self.assertEqual(langs, [LangEnum.arkts, LangEnum.rust, LangEnum.javascript, LangEnum.cpp])
        self.assertIn((LangEnum.rust, 'library/src/main/rust'), plan)

    def test_explicit_multilang_strict_scoping(self):
        plan = detect_hybrid_plan(
            self.tmp.name,
            LangEnum.arkts,
            explicit_langs=[LangEnum.arkts, LangEnum.javascript],
            auto_detect=False,
        )
        # Must NOT auto-add Rust or C++ even though they exist in the repo.
        self.assertEqual(plan, [(LangEnum.arkts, ''), (LangEnum.javascript, '')])

    def test_explicit_multilang_locates_rust_crate(self):
        plan = detect_hybrid_plan(
            self.tmp.name,
            LangEnum.arkts,
            explicit_langs=[LangEnum.arkts, LangEnum.rust],
            auto_detect=False,
        )
        self.assertEqual(plan, [(LangEnum.arkts, ''), (LangEnum.rust, 'library/src/main/rust')])


class TestRepoContextBudget(unittest.TestCase):
    def test_all_modules_preserved_under_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = EvaContext(
                repo='big', lang=LangEnum.arkts,
                doc_path=os.path.join(tmp, 'd'),
                resource_path=os.path.join(tmp, 'r'),
                output_path=os.path.join(tmp, 'o'),
            )
            ctx.callgraph = nx.DiGraph()
            modules = []
            for idx in range(95):
                sigs = []
                for j in range(30):
                    sig = f'@abcdef0123456789abcdef0123456789/library/src/main/ets/mod_{idx}.ets: Cls{idx}.op_{j}(a, b)'
                    ctx.callgraph.add_node(sig, attr=FuncDef(signature=sig, name=f'op_{j}', code='', filename=f'mod_{idx}.ets'))
                    sigs.append(sig)
                modules.append(ModuleDoc(
                    name=f'ChartModule_{idx:02d}',
                    description=f'Provides chart capability #{idx}, including CombinedChart variant {idx}.',
                    functions=sigs,
                ))
            rendered = _build_repo_modules_context(ctx, modules, max_chars=25000)
            self.assertLessEqual(len(rendered), 25000)
            # First and last modules must both be present (no tail truncation!)
            self.assertIn('### ChartModule_00', rendered)
            self.assertIn('### ChartModule_94', rendered)
            overview = _build_repo_modules_overview(modules, max_chars=12000)
            self.assertIn('ChartModule_00', overview)
            self.assertIn('ChartModule_94', overview)


class TestJsAndCppPublicApiHardening(unittest.TestCase):
    def test_js_commonjs_reexports_and_proto_alias(self):
        js_script = Path(__file__).resolve().parent.parent / 'metrics' / 'js_public_api.cjs'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'package.json').write_text(json.dumps({'main': 'index.js'}), encoding='utf-8')
            (root / 'node.js').write_text(
                'var Node = function(t) { this.type = t; };\n'
                'var proto = Node.prototype;\n'
                'proto.unlink = function() {};\n'
                'module.exports = Node;\n',
                encoding='utf-8',
            )
            (root / 'parser.js').write_text(
                'function Parser(opts) { this.opts = opts; }\n'
                'Parser.prototype.parse = function(s) { return s; };\n'
                'module.exports = Parser;\n',
                encoding='utf-8',
            )
            (root / 'index.js').write_text(
                'var Parser = require("./parser");\n'
                'module.exports = { Parser, Node: require("./node") };\n',
                encoding='utf-8',
            )
            proc = subprocess.run(
                ['node', str(js_script), 'classes', str(root)],
                capture_output=True, text=True, check=False,
            )
            if proc.returncode != 0:
                self.skipTest(f'node/typescript unavailable: {proc.stderr.strip()}')
            items = json.loads(proc.stdout)
            by_name = {item['name']: item for item in items}
            self.assertIn('Parser', by_name)
            self.assertIn('Node', by_name)
            self.assertIn('proto.unlink', by_name['Node']['code'])

    def test_cpp_multiline_class_and_inheritance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'src'
            src.mkdir()
            (src / 'Cursor.h').write_text(
                'namespace demo {\n'
                'template <class Derived>\n'
                'class CursorBase\n'
                '{\n'
                ' public:\n'
                '  int read() { return 42; }\n'
                '};\n'
                'class Cursor\n'
                '    : public CursorBase<Cursor>\n'
                '{\n'
                ' public:\n'
                '  int peek() { return 1; }\n'
                '};\n'
                '}\n',
                encoding='utf-8',
            )
            ctx = EvaContext(
                repo='cpp_test', lang=LangEnum.cpp,
                doc_path=str(root / 'd'), resource_path=str(src), output_path=str(root / 'o'),
            )
            ctx.callgraph = nx.DiGraph()
            ctx.clazz_callgraph = nx.DiGraph()
            enrich_public_headers(ctx)
            if not ctx.clazz_callgraph.nodes:
                self.skipTest('Universal ctags unavailable')
            cnames = {c.name for c in ctx.clazz_iter()}
            self.assertIn('Cursor', cnames)
            self.assertIn('CursorBase', cnames)
            sigs = [f.signature for f in ctx.func_iter()]
            self.assertTrue(any('Cursor::read' in s for s in sigs), f'Expected inherited Cursor::read in {sigs}')


if __name__ == '__main__':
    unittest.main()
