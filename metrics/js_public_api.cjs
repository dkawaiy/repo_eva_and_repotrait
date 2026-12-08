const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");

const mode = process.argv[2];
const root = fs.realpathSync(process.argv[3]);
const skipped = new Set([".git", "node_modules", "test", "tests", "__tests__", "ohostest",
  "benchmark", "benchmarks", "fixtures", "example", "examples", "coverage"]);
const extensions = [".js", ".mjs", ".cjs", ".ts", ".ets"];
const relative = file => path.relative(root, file).split(path.sep).join("/");

function readSource(file) {
  return ts.createSourceFile(file, fs.readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
}

function resolveLocal(dir, name) {
  const base = path.resolve(dir, name);
  const rel = relative(base);
  if (rel.startsWith("../") || path.isAbsolute(rel) || rel.split("/").some(p => skipped.has(p.toLowerCase()))) return;
  return [base, ...extensions.map(e => base + e), ...extensions.map(e => path.join(base, "index" + e))]
    .find(file => extensions.includes(path.extname(file)) && fs.statSync(file, {throwIfNoEntry: false})?.isFile() &&
      !relative(fs.realpathSync(file)).startsWith("../"));
}

function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, child => walk(child, visit));
}

const hasModifier = (node, kind) => node.modifiers?.some(m => m.kind === kind);
const callable = node => node && (ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node));
const classLike = node => node && (ts.isClassDeclaration(node) || ts.isClassExpression(node));

function publicTypes() {
  const packageFile = path.join(root, "package.json");
  const pkg = fs.lstatSync(packageFile, {throwIfNoEntry:false})?.isFile() ? JSON.parse(fs.readFileSync(packageFile, "utf8")) : {};
  const rootExport = typeof pkg.exports === "string" ? pkg.exports : pkg.exports?.["."] ?? pkg.exports;
  const esm = rootExport?.import?.default ?? rootExport?.import ?? rootExport?.default;
  const entries = [pkg.module, esm, pkg.main, "index"].filter(p => typeof p === "string");
  const active = new Set();

  function resolveRequire(expr, dir) {
    if (!expr) return null;
    if (ts.isCallExpression(expr) && ts.isIdentifier(expr.expression) && expr.expression.text === "require" &&
        expr.arguments.length >= 1 && ts.isStringLiteral(expr.arguments[0]) && expr.arguments[0].text.startsWith(".")) {
      const target = resolveLocal(dir, expr.arguments[0].text);
      return target ? {file: target, name: "default"} : null;
    }
    if (ts.isPropertyAccessExpression(expr) && ts.isIdentifier(expr.name)) {
      const inner = resolveRequire(expr.expression, dir);
      if (inner && inner.name === "default") return {file: inner.file, name: expr.name.text};
    }
    return null;
  }

  function exportsOf(file) {
    if (active.has(file)) return new Map();
    active.add(file);
    const dir = path.dirname(file);
    const source = readSource(file);
    const definitions = new Map(), prototypes = new Map(), requests = new Map();
    const imports = new Map(), protoAliases = new Map();
    const exported = new Map();
    const add = (name,node) => {
      if (!definitions.has(name)) definitions.set(name, []);
      definitions.get(name).push(node);
    };
    const addProto = (clsName, snippet) => {
      const records = prototypes.get(clsName) ?? [];
      if (records.length < 12) {
        records.push(snippet.length > 400 ? snippet.slice(0, 400) + " /* ... */" : snippet);
        prototypes.set(clsName, records);
      }
    };
    const protoOwnerOfExpr = expr => {
      if (!expr) return null;
      if (ts.isBinaryExpression(expr) && expr.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
        return protoOwnerOfExpr(expr.left);
      }
      const m = /^([A-Za-z_$][\w$]*)\.prototype$/.exec(expr.getText(source).trim());
      return m ? m[1] : null;
    };
    walk(source,node => {
      if (node.name && (classLike(node) || callable(node) && node.body)) add(node.name.text,node);
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)) {
        if (callable(node.initializer) || classLike(node.initializer)) add(node.name.text,node.initializer);
        const aliasTarget = protoOwnerOfExpr(node.initializer);
        if (aliasTarget) protoAliases.set(node.name.text, aliasTarget);
        const reqInfo = resolveRequire(node.initializer, dir);
        if (reqInfo) imports.set(node.name.text, reqInfo);
      }
      if (ts.isVariableDeclaration(node) && ts.isObjectBindingPattern(node.name)) {
        const reqInfo = resolveRequire(node.initializer, dir);
        if (reqInfo && reqInfo.name === "default") {
          for (const elem of node.name.elements) {
            if (ts.isIdentifier(elem.name)) {
              const propName = elem.propertyName && ts.isIdentifier(elem.propertyName) ? elem.propertyName.text : elem.name.text;
              imports.set(elem.name.text, {file: reqInfo.file, name: propName});
            }
          }
        }
      }
      if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.EqualsToken) return;
      const lhs = node.left.getText(source).trim();
      const proto = /^([A-Za-z_$][\w$]*)\.prototype(?:\.|$)/.exec(lhs);
      if (proto) {
        addProto(proto[1], node.getText(source));
      } else if (ts.isIdentifier(node.left)) {
        const aliasTarget = protoOwnerOfExpr(node.right);
        if (aliasTarget) protoAliases.set(node.left.text, aliasTarget);
      } else {
        const aliasProp = /^([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)$/.exec(lhs);
        if (aliasProp && protoAliases.has(aliasProp[1])) {
          addProto(protoAliases.get(aliasProp[1]), node.getText(source));
        }
      }
      const commonjs = /^(?:module\.exports|exports)(?:\.([A-Za-z_$][\w$]*))?$/.exec(lhs);
      if (!commonjs) return;
      const exportKey = commonjs[1] ?? "default";
      if (ts.isIdentifier(node.right)) {
        requests.set(exportKey, node.right.text);
      } else if (!commonjs[1] && ts.isObjectLiteralExpression(node.right)) {
        for (const prop of node.right.properties) {
          if (ts.isShorthandPropertyAssignment(prop)) {
            requests.set(prop.name.text, prop.name.text);
          } else if (ts.isPropertyAssignment(prop) && (ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name))) {
            const propKey = prop.name.text;
            if (ts.isIdentifier(prop.initializer)) {
              requests.set(propKey, prop.initializer.text);
            } else {
              const reqInfo = resolveRequire(prop.initializer, dir);
              if (reqInfo) {
                const nested = exportsOf(reqInfo.file);
                if (nested.has(reqInfo.name)) exported.set(propKey, {...nested.get(reqInfo.name), name: propKey});
              }
            }
          }
        }
      } else {
        const reqInfo = resolveRequire(node.right, dir);
        if (reqInfo) {
          const nested = exportsOf(reqInfo.file);
          if (nested.has(reqInfo.name)) {
            const item = nested.get(reqInfo.name);
            exported.set(exportKey, {...item, name: exportKey === "default" ? item.name : exportKey});
          }
        }
      }
    });
    for (const statement of source.statements) {
      if (ts.isImportDeclaration(statement) && !statement.importClause?.isTypeOnly &&
          ts.isStringLiteral(statement.moduleSpecifier) && statement.moduleSpecifier.text.startsWith(".")) {
        const target = resolveLocal(dir, statement.moduleSpecifier.text);
        if (target && statement.importClause) {
          if (statement.importClause.name) {
            imports.set(statement.importClause.name.text, {file: target, name: "default"});
          }
          if (statement.importClause.namedBindings && ts.isNamedImports(statement.importClause.namedBindings)) {
            for (const elem of statement.importClause.namedBindings.elements) {
              if (elem.isTypeOnly) continue;
              const importedName = elem.propertyName?.text ?? elem.name.text;
              imports.set(elem.name.text, {file: target, name: importedName});
            }
          }
        }
      }
      if (ts.isExportAssignment(statement) && ts.isIdentifier(statement.expression)) {
        requests.set("default",statement.expression.text);
      }
      if ((callable(statement) || classLike(statement)) && statement.name &&
           hasModifier(statement,ts.SyntaxKind.ExportKeyword)) {
        requests.set(hasModifier(statement,ts.SyntaxKind.DefaultKeyword) ? "default" : statement.name.text, statement.name.text);
      }
      if (ts.isVariableStatement(statement) && hasModifier(statement,ts.SyntaxKind.ExportKeyword)) {
        for (const decl of statement.declarationList.declarations) {
          if (ts.isIdentifier(decl.name)) requests.set(decl.name.text,decl.name.text);
        }
      }
      if (!ts.isExportDeclaration(statement) || statement.isTypeOnly) continue;
      const specifier = statement.moduleSpecifier;
      const target = specifier && ts.isStringLiteral(specifier) && specifier.text.startsWith(".") &&
        resolveLocal(dir,specifier.text);
      const nested = target ? exportsOf(target) : null;
      if (!statement.exportClause && nested) {
        for (const [name, item] of nested) if (name !== "default") exported.set(name,item);
      } else if (statement.exportClause && ts.isNamedExports(statement.exportClause)) {
        for (const {name,propertyName,isTypeOnly} of statement.exportClause.elements) {
          if (isTypeOnly) continue;
          const local = propertyName?.text ?? name.text;
          if (nested?.has(local)) exported.set(name.text,{...nested.get(local), name:name.text});
          else if (!specifier) requests.set(name.text,local);
        }
      }
    }
    for (const [publicName, localName] of requests) {
      const shapes = prototypes.get(localName) ?? [];
      const declaration = definitions.get(localName)?.find(node => classLike(node) || shapes.length ||
        (/^[A-Z]/.test(localName) && /\b(?:this\s*[.\[]|return\s*\{)/.test(node.getText(source))));
      if (declaration) {
        const enclosing = declaration.parent && ts.isVariableDeclaration(declaration.parent) ? declaration.parent : declaration;
        const exportLine = source.statements.find(node => ts.isExportAssignment(node) &&
          node.expression.getText(source) === localName)?.getText(source);
        const code = [enclosing.getText(source),...shapes.slice(0,8),exportLine].filter(Boolean).join("\n\n");
        exported.set(publicName,{name: publicName === "default" ? localName : publicName,filename:relative(file),code});
      } else if (imports.has(localName)) {
        const imp = imports.get(localName);
        const nested = exportsOf(imp.file);
        if (nested.has(imp.name)) {
          const item = nested.get(imp.name);
          exported.set(publicName, {...item, name: publicName === "default" ? item.name : publicName});
        }
      }
    }
    active.delete(file);
    return exported;
  }
  for (const entry of entries) {
    const file = resolveLocal(root,entry);
    if (!file) continue;
    const records = [...exportsOf(file).values()];
    if (records.length) return [...new Map(records.map(item => [item.name,item])).values()];
  }
  return [];
}

function publicDeclaredCalls() {
  const results = new Map();
  const indexNames = ["index.ts", "Index.ts", "index.ets", "Index.ets"];
  function visitPackage(dir, depth) {
    const declarationFile = path.join(dir,"index.d.ts");
    if (fs.lstatSync(declarationFile,{throwIfNoEntry:false})?.isFile()) {
      for (const index of indexNames) {
        const file = path.join(dir,index);
        if (!fs.lstatSync(file,{throwIfNoEntry:false})?.isFile()) continue;
        const entry = readSource(file);
        for (const statement of entry.statements) {
          if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier) ||
              !statement.moduleSpecifier.text.startsWith(".")) continue;
          const binding = statement.importClause?.name?.text;
          const implementationFile = resolveLocal(dir,statement.moduleSpecifier.text);
          if (!binding || !implementationFile || !/\.[cm]?js$/.test(implementationFile)) continue;
          const reexported = entry.statements.some(item =>
            ts.isExportAssignment(item) && item.expression.getText(entry)===binding ||
            ts.isExportDeclaration(item) && !item.moduleSpecifier && item.exportClause &&
              ts.isNamedExports(item.exportClause) && item.exportClause.elements.some(e=>(e.propertyName ?? e.name).text===binding));
          if (reexported) collect(binding,declarationFile,implementationFile);
        }
      }
    }
    if (depth===4) return;
    for (const entry of fs.readdirSync(dir,{withFileTypes:true})) {
      if (entry.isDirectory() && !entry.name.startsWith(".") && !skipped.has(entry.name.toLowerCase())) {
        visitPackage(path.join(dir,entry.name),depth+1);
      }
    }
  }

  function collect(binding,declarationFile,implementationFile) {
    const program=ts.createProgram([declarationFile],{noLib:true,noResolve:true,skipLibCheck:true});
    const source=program.getSourceFile(declarationFile);
    const checker=program.getTypeChecker();
    let namespace;
    walk(source,node=>{
      if (ts.isModuleDeclaration(node) && node.name.getText(source)===binding) namespace=node;
    });
    if (!namespace) return;
    const symbol=checker.getSymbolAtLocation(namespace.name);
    if (!symbol) return;
    const implementation=readSource(implementationFile);
    const evidence=new Map();
    const prefix=binding.replace(/[.*+?^$(){}|[\]\\]/g,"\\$&");
    const calls = new RegExp("\\b"+prefix+"((?:\\.[A-Za-z_$][\\w$]*)+)\\s*\\(","g");
    walk(implementation,node=>{
      if (!ts.isExpressionStatement(node) && !ts.isPropertyAssignment(node)) return;
      const text=implementation.text.slice(node.getFullStart(),node.getStart(implementation));
      for (const comment of text.matchAll(/\/\*\*[\s\S]*?\*\//g)) {
        const raw=comment[0];
        if (!raw.includes("@example")) continue;
        for (const match of raw.matchAll(calls)) {
          const key=binding+match[1];
          if (!evidence.has(key)) evidence.set(key,{
            key, code:raw.trim()+"\n"+node.getText(implementation).slice(0,1400)
          });
        }
      }
    });
    function inspect(type,qualified,depth) {
      if (depth===3) return;
      for (const member of checker.getPropertiesOfType(type)) {
        const decl=member.valueDeclaration ?? member.declarations?.[0];
        if (!decl || decl.getSourceFile()!==source || !/^[A-Za-z$][\w$]*$/.test(member.name)) continue;
        const name=qualified+"."+member.name;
        const memberType=checker.getTypeOfSymbolAtLocation(member,decl);
        const signature=memberType.getCallSignatures()[0];
        const proof=evidence.get(name);
        if (signature && proof) {
          const params=signature.parameters.map(param=>({
            name:param.name,
            type:checker.typeToString(checker.getTypeOfSymbolAtLocation(param,param.valueDeclaration ?? decl))
          }));
          const definition=signature.getDeclaration();
          results.set(name,{
            name, filename:relative(implementationFile), params,
            code:"// Public declaration: "+name+checker.signatureToString(signature)+"\n"+
              decl.getText(source)+"\n"+(definition && definition!==decl ? definition.getText(source)+"\n" : "")+
              "// Implementation and usage evidence\n"+proof.code
          });
        } else if (!signature) inspect(memberType,name,depth+1);
      }
    }
    inspect(checker.getTypeOfSymbolAtLocation(symbol,namespace),binding,0);
  }
  visitPackage(root,0);
  return [...results.values()];
}

process.stdout.write(JSON.stringify(mode==="classes" ? publicTypes() : publicDeclaredCalls()));
