import json
import os
import re
import subprocess
import sys
from os.path import join as pjoin
from typing import Set, List

import networkx as nx
from loguru import logger

from utils import LangEnum, remove_cycle
from .cpp_public_api import enrich_public_headers
from . import ClazzDef
from .metric import Metric, EvaContext, FuncDef, FieldDef, is_test_path


# 使用ctags和joern工具解析C/C++代码
class CParser(Metric):

    def eva(self, ctx: EvaContext):
        # joern 解析软件
        if not os.path.exists(pjoin(ctx.output_path, 'methods.jsonl')):
            if sys.platform.startswith("win"):
                subprocess.run(
                    f'joern.bat --script {pjoin('metrics', 'parse.sc')} --param """output={ctx.output_path}""" --param """path={ctx.resource_path}"""',
                    shell=True
                )#
            else:                           
                subprocess.run(['joern', '--script', pjoin('metrics', 'parse.sc'), '--param', f'output={ctx.output_path}',
                                '--param', f'path={ctx.resource_path}'])
        # 读取函数调用图
        self._load_callgraph(ctx)
        logger.info(
            f'[CParser] callgraph size: {len(ctx.callgraph.nodes)}({len(ctx.api_iter())}), {len(ctx.callgraph.edges)}')
        # 读取类调用图
        self._load_clazz_callgraph(ctx)
        if ctx.lang == LangEnum.cpp:
            enrich_public_headers(ctx)
        logger.info(
            f'[CParser] clazz callgraph size: {len(ctx.clazz_callgraph.nodes)}, {len(ctx.clazz_callgraph.edges)}')

    @classmethod
    def file_encoding(cls,path):
        encodings = ['utf-8', 'gbk', 'utf-16', 'ISO-8859-1']
        for enc in encodings:
            try:
                with open(path, encoding=enc) as f:
                    content = f.read()
                return enc
            except UnicodeDecodeError:
                continue
        raise UnicodeDecodeError("无法识别编码")
    
    @classmethod
    def _load_callgraph(cls, ctx: EvaContext):
        callgraph = nx.DiGraph()

        encoding = cls.file_encoding(pjoin(ctx.output_path, 'methods.jsonl'))
        with open(pjoin(ctx.output_path, 'methods.jsonl'), 'r', encoding=encoding) as f:
            for line in f:
                content = json.loads(line.strip())
                name = content['name']
                signature = content['signature']
                filename = content['filename']
                if is_test_path(filename):
                    continue
                access = cls._get_access(content['modifier'])
                beginLine = content['beginLine']
                endLine = content['endLine']
                # 如果文件不存在，跳过
                if not os.path.exists(pjoin(ctx.resource_path, filename)):
                    logger.warning(f'[CParser] file {filename} not found, skip')
                    continue
                encoding = cls.file_encoding(pjoin(ctx.resource_path, filename))
                with open(pjoin(ctx.resource_path, filename), 'r',encoding=encoding) as f2:
                    code = ''.join(f2.readlines()[int(beginLine) - 1: int(endLine)])
                # Include real definitions, including inline templates and source-only helpers.
                # Keep explicit pure/defaulted members, but omit ordinary prototypes.
                has_body = content.get('hasBody', '{' in code)
                declaration = content.get('declaration', '') or code
                explicit_member = re.search(r'=\s*(?:0|default|delete)\s*;?\s*$', declaration)
                if (not has_body or declaration.rstrip().endswith(';')) and not explicit_member:
                    continue
                visible = 'LAMBDA' not in content['modifier'] and not name.startswith('<')
                params = list(map(lambda x: FieldDef(name=x['name'], signature=x['type']), content['params']))
                callgraph.add_node(signature,
                                attr=FuncDef(name=name, signature=signature, params=params, filename=filename,
                                                code=code, visible=visible, access=access))
        with open(pjoin(ctx.output_path, 'methods.jsonl'), 'r', encoding=cls.file_encoding(pjoin(ctx.output_path, 'methods.jsonl'))) as f:
            for line_1 in f:
                content = json.loads(line_1.strip())
                signature = content['signature']
                if signature not in callgraph:
                    continue
                filename = content['filename']
                #如果函数文件不存在跳过
                if not os.path.exists(pjoin(ctx.resource_path, filename)):
                    logger.warning(f'[CParser] file {filename} not found, skip')
                    continue
                for t in content['callees']:#如果callee节点在callgraph中，则添加边
                    if t in callgraph.nodes:
                        signature = content['signature']
                        # 如果函数签名在callgraph中，则添加边
                        callgraph.add_edge(signature, t)

        ctx.callgraph = remove_cycle(callgraph)

    @classmethod
    def _load_clazz_callgraph(cls, ctx: EvaContext):
        clazz_callgraph = nx.DiGraph()
        encoding = cls.file_encoding(pjoin(ctx.output_path, 'structs.jsonl'))
        with open(pjoin(ctx.output_path, 'structs.jsonl'), 'r',encoding = encoding) as f:
            for line in f:
                content = json.loads(line.strip())
                name = content['name']
                signature = content['fullname']
                filename = content['filename']
                if is_test_path(filename):
                    continue
                fields = list(
                    map(lambda x: FieldDef(name=x['name'], signature=x['type'], access=cls._get_access(x['modifier'])),
                        content['attributes']))
                funcs = list(map(lambda n: ctx.func(n), content['methods']))
                # 如果funcs为空，过滤掉
                funcs = list(filter(lambda x: x is not None, funcs))
                # 如果没有相关函数，则尝试为其绑定函数
                if len(funcs) == 0:
                    for node in ctx.callgraph.nodes():
                        node: FuncDef = ctx.callgraph.nodes[node]['attr']
                        if any(map(lambda x: cls._trim_type(x.signature) == name, node.params)):
                            funcs.append(node)
                    funcs = funcs[:5]
                code = content.get('code') or cls._build_class_code(signature, fields, funcs)
                clazz_callgraph.add_node(signature,
                                         attr=ClazzDef(signature=signature, filename=filename, code=code,
                                                       functions=funcs, name=name,
                                                       fields=fields))
            # 组合关系
            for node in list(clazz_callgraph.nodes()):
                node: ClazzDef = clazz_callgraph.nodes[node]['attr']
                for f in node.fields:
                    # 如果属性的类型是其他类，则添加边
                    t = cls._trim_type(f.signature)
                    if t in clazz_callgraph.nodes:
                        clazz_callgraph.add_edge(node.signature, t)
        ctx.clazz_callgraph = remove_cycle(clazz_callgraph)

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

    @classmethod
    def _get_visible_functions(cls, ctx: EvaContext) -> Set[str]:
        # ctags 生成.h中的函数列表
        if not os.path.exists(pjoin(ctx.output_path, 'tags')):
            subprocess.run(['ctags', '-R', '--languages=C,C++', '--c-kinds=p', '-f', pjoin(ctx.output_path, 'tags'),
                            ctx.resource_path])
        s = set()
        with open(pjoin(ctx.output_path, 'tags'), 'r') as f:
            for l in f:
                args: List[str] = l.strip().split('\t')
                name = args[0]
                filename = args[1]
                if filename.endswith(('.h', '.hpp')):
                    s.add(name)
        return s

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
