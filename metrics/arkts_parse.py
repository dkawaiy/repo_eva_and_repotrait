import json
import os
import shutil
import subprocess
import tempfile
from utils import remove_cycle
import networkx as nx
import pydot
from .js_parser import read_js_public_api
from os.path import join as pjoin
from .metric import Metric, FuncDef, FieldDef, EvaContext, ClazzDef, is_test_path
from typing import Set, List
import re
from loguru import logger
import sys
# @Author: 段庸
class arktsParser(Metric):

    @classmethod
    def _load_callgraph(cls, ctx: EvaContext):
        #visible_sets = cls._get_visible_functions(ctx)
        callgraph = nx.DiGraph()

        with open(pjoin(ctx.output_path, 'methods.jsonl'), 'r') as f:
            for line in f:
                content = json.loads(line.strip())
                name = content['name']
                #visible = name in visible_sets and 'STATIC' not in content['modifier']
                signature = content['signature']
                filename = content['filename']
                if is_test_path(filename):
                    logger.info(f'[arktsParser] skip test/benchmark source: {filename}')
                    continue
                #access = cls._get_access(content['modifier'])
                beginLine = content['beginLine']
                #endLine = content['endLine']
                code = content['code']
                params = list(map(lambda x: FieldDef(name=x['name'], signature=x['type']), content['params']))
                callgraph.add_node(signature,
                                   attr=FuncDef(name=name, signature=signature, params=params, filename=filename,
                                                code=code, visible=True, access=content.get('access', 'public')))
        with open(pjoin(ctx.output_path, 'methods.jsonl'), 'r') as f:        
            for line in f:
                content = json.loads(line.strip())
                signature = content['signature']
                outer = content.get('outermethod')
                if outer and outer in callgraph:
                    callgraph.add_edge(outer, signature)
                for t in content['callees']:
                    if signature in callgraph and t in callgraph:
                        callgraph.add_edge(signature, t)
        ctx.callgraph = callgraph

    @classmethod
    def _load_clazz_callgraph(cls, ctx: EvaContext):
        clazz_callgraph = nx.DiGraph()
        records = {}
        class_keys = {}
        owners = {}
        with open(pjoin(ctx.output_path, 'classes.jsonl'), 'r') as f:
            for line in f:
                content = json.loads(line.strip())
                name = content['name']
                signature = content['fullname']
                filename = content['filename']
                if is_test_path(filename):
                    logger.info(f'[arktsParser] skip test/benchmark class: {filename}')
                    continue
                fields = list(
                    map(lambda x: FieldDef(name=x['name'], signature=x['type'], access=x['access']),
                        content['attributes']))
                funcs = [f for m in content['methods'] if (f := ctx.func(m['signature'])) is not None]
                code = content.get('code') or cls._build_class_code(signature, fields, funcs)
                clazz_callgraph.add_node(signature,
                                         attr=ClazzDef(signature=signature, filename=filename, code=code,
                                                       functions=funcs, name=name,
                                                       fields=fields))
                records[signature] = content
                if content.get('classKey'):
                    class_keys[content['classKey']] = signature
                for func in funcs:
                    owners[func.signature] = signature

        def add_relation(source, target, kind):
            if source is None or target is None or source == target:
                return
            if not clazz_callgraph.has_edge(source, target):
                clazz_callgraph.add_edge(source, target, kinds=set())
            clazz_callgraph[source][target]['kinds'].add(kind)

        for signature, content in records.items():
            add_relation(signature, class_keys.get(content.get('parentKey')), 'extends')
            for key in content.get('interfaceKeys', []):
                add_relation(signature, class_keys.get(key), 'implements')
            for attribute in content['attributes']:
                for key in attribute.get('classKeys', []):
                    add_relation(signature, class_keys.get(key), 'field')
        for caller, callee in ctx.callgraph.edges():
            add_relation(owners.get(caller), owners.get(callee), 'calls')

        ctx.callgraph = remove_cycle(ctx.callgraph)
        ctx.clazz_callgraph = clazz_callgraph

    @classmethod
    def _build_class_code(cls, signature: str, fields: List[FieldDef], functions: List[FuncDef]) -> str:
        code = 'class ' + signature + ' {\n'
        for access in ['public', 'protected', 'private']:
            filter_fields = list(filter(lambda x: x.access == access, fields))
            filter_functions = list(filter(lambda x: x.access == access, functions))
            if len(filter_fields) == 0 and len(filter_functions) == 0:
                continue
            s = f'{access}:\n'
            for f in filter_fields:
                s += f'  {f.signature} {f.name};\n'
            if len(filter_fields) > 0:
                s += '\n'
            for f in filter_functions:
                s += f'  {f.signature};\n'
            code += s
        code += '};'
        return code

    # 去除类型中的修饰符
    @classmethod
    def _trim_type(cls, t: str) -> str:
        return re.sub(r'[*&]|(\[\d*])|const|volatile|restrict', '', t).strip()

    @classmethod
    def _get_access(cls, modifier: str) -> str:
        if 'PRIVATE' in modifier:
            return 'private'
        elif 'PROTECTED' in modifier:
            return 'protected'
        return 'public'
    

    def eva(self, ctx: EvaContext):
        # 解析软件
        if not os.path.exists(pjoin(ctx.output_path, 'methods.jsonl')):
            if sys.platform.startswith("win"):
                subprocess.run(
                    f'npx ts-node /arkanalyzer/arkts_parse.ts "{ctx.resource_path}" "{ctx.output_path}"',
                    shell=True
                )#在windows运行这个地方要改成对应的目录
            else:
                ark_dir = os.environ.get('ARK_ANALYZER_DIR')
                ark_script = os.environ.get('ARK_ANALYZER_SCRIPT')
                if ark_dir and ark_script and os.path.isfile(ark_script):
                    ts_node_bin = pjoin(ark_dir, 'node_modules/ts-node/dist/bin.js')
                    cmd = (['node', ts_node_bin, '--transpile-only', ark_script,
                            os.path.abspath(ctx.resource_path), os.path.abspath(ctx.output_path)]
                           if os.path.isfile(ts_node_bin)
                           else ['npx', 'ts-node', '--transpile-only', ark_script,
                                 os.path.abspath(ctx.resource_path), os.path.abspath(ctx.output_path)])
                    subprocess.run(cmd, cwd=ark_dir, check=True, timeout=900)
                else:
                    print(ctx.resource_path,ctx.output_path)
                    src = "/root/metrics/arkts_parse.ts"
                    dst = "/arkanalyzer/arkts_parse.ts"
                    # 每次运行前覆盖
                    shutil.copyfile(src, dst)
                    subprocess.run([
                        'npx', 'ts-node', '--transpile-only', '/arkanalyzer/arkts_parse.ts',
                        pjoin('/root',ctx.resource_path),
                        pjoin('/root',ctx.output_path)
                    ], cwd='/arkanalyzer', check=True)
        # 读取函数调用图
        self._load_callgraph(ctx)
        names = {node.name for node in ctx.func_iter()}
        for public in read_js_public_api(ctx, 'declarations'):
            name = public['name']
            if name in names or is_test_path(public['filename']):
                continue
            params = [FieldDef(name=item['name'], signature=item['type']) for item in public['params']]
            signature = f'{name}({", ".join(param.name for param in params)})'
            ctx.callgraph.add_node(signature, attr=FuncDef(
                name=name, signature=signature, filename=public['filename'],
                code=public['code'], params=params))
            names.add(name)
        logger.info(
            f'[CParser] callgraph size: {len(ctx.callgraph.nodes)}({len(ctx.api_iter())}), {len(ctx.callgraph.edges)}')
        # 读取类调用图
        self._load_clazz_callgraph(ctx)
        logger.info(
            f'[CParser] clazz callgraph size: {len(ctx.clazz_callgraph.nodes)}, {len(ctx.clazz_callgraph.edges)}')

