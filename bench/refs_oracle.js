// Independent ground truth: TypeScript's own language service.
// usage: node refs_oracle.js <repoRoot> <sampleSize> <seed> <out.json> [extraPathsJson]
//   ORACLE_MEMBERS=1  sample class methods instead of exported top-level symbols
//   ORACLE_ONLY=A,B   only the symbols with these names
const ts = require("typescript");
const fs = require("fs");
const path = require("path");
const [root, nStr, seedStr, outFile, extraPaths] = process.argv.slice(2);
const N = parseInt(nStr, 10);
let seed = parseInt(seedStr, 10);
const rnd = () => { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; };

// The files a developer would call source: what git tracks or would track. (Skipping every
// directory named "build" or "dist" loses real code: trpc keeps build scripts in www/build.)
const SKIP = new Set(["node_modules", ".git", "coverage", ".next"]);
let files = [];
const isSource = n => /\.(ts|tsx)$/.test(n) && !/\.d\.ts$/.test(n);
try {
  const listed = require("child_process").execFileSync("git", ["ls-files", "-co", "--exclude-standard"],
    { cwd: root, maxBuffer: 1 << 28 }).toString().split("\n").filter(Boolean);
  files = listed.filter(p => isSource(p) && !p.split("/").includes("node_modules")).map(p => path.join(root, p))
    .filter(p => fs.existsSync(p));
} catch (e) { files = []; }
if (!files.length) {
  SKIP.add("dist"); SKIP.add("build"); SKIP.add("out");
  (function walk(dir) {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (e.isSymbolicLink()) continue;
      const p = path.join(dir, e.name);
      if (e.isDirectory()) { if (!SKIP.has(e.name) && !e.name.startsWith(".")) walk(p); }
      else if (isSource(e.name)) files.push(p);
    }
  })(root);
}

const cfgPath = path.join(root, "tsconfig.json");
let options = {};
if (fs.existsSync(cfgPath)) {
  const raw = ts.readConfigFile(cfgPath, ts.sys.readFile);
  options = ts.parseJsonConfigFileContent(raw.config || {}, ts.sys, root).options;
}
options.noEmit = true; options.types = []; options.skipLibCheck = true; options.allowJs = false;
if (extraPaths) { options.baseUrl = root; options.paths = Object.assign({}, options.paths, JSON.parse(extraPaths)); }

const versions = new Map(files.map(f => [f, "1"]));
const host = {
  getScriptFileNames: () => files,
  getScriptVersion: f => versions.get(f) || "1",
  getScriptSnapshot: f => fs.existsSync(f) ? ts.ScriptSnapshot.fromString(fs.readFileSync(f, "utf8")) : undefined,
  getCurrentDirectory: () => root,
  getCompilationSettings: () => options,
  getDefaultLibFileName: o => ts.getDefaultLibFilePath(o),
  fileExists: ts.sys.fileExists, readFile: ts.sys.readFile, readDirectory: ts.sys.readDirectory,
  directoryExists: ts.sys.directoryExists, getDirectories: ts.sys.getDirectories, realpath: ts.sys.realpath,
};
// One program for the whole repository, but every file resolves its imports with the nearest
// tsconfig.json, as its own package's compiler would: path aliases (`~/x`) differ per package.
const cfgCache = new Map();
function optionsFor(file) {
  const seen = [];
  let dir = path.dirname(file), found = options;
  for (;;) {
    if (cfgCache.has(dir)) { found = cfgCache.get(dir); break; }
    seen.push(dir);
    const p = path.join(dir, "tsconfig.json");
    if (fs.existsSync(p)) {
      const parsed = ts.parseJsonConfigFileContent(ts.readConfigFile(p, ts.sys.readFile).config || {}, ts.sys, dir).options;
      found = Object.assign({}, options, parsed, { noEmit: true, types: [], skipLibCheck: true, allowJs: false,
                                                    allowImportingTsExtensions: true });
      break;
    }
    const up = path.dirname(dir);
    if (dir === root || up === dir) break;
    dir = up;
  }
  for (const d of seen) cfgCache.set(d, found);
  return found;
}
// Workspace packages are not installed here (no node_modules), so a package import that the
// nearest tsconfig cannot place falls back to the root tsconfig's `paths`, which monorepos
// use to point `@scope/pkg` at its source.
host.resolveModuleNameLiterals = (literals, containingFile) =>
  literals.map(l => {
    const near = ts.resolveModuleName(l.text, containingFile, optionsFor(containingFile), ts.sys);
    return near.resolvedModule ? near : ts.resolveModuleName(l.text, containingFile, options, ts.sys);
  });
const ls = ts.createLanguageService(host, ts.createDocumentRegistry());
const program = ls.getProgram();
const isTest = f => /(^|\/)(tests?|__tests__|__mocks__|e2e|fixtures)(\/|$)|\.(test|spec|stories)\.[a-z]+$/.test(f);
const rel = f => path.relative(root, f).split(path.sep).join("/");

const candidates = [];
for (const f of files) {
  if (isTest(rel(f))) continue;
  const sf = program.getSourceFile(f);
  if (!sf) continue;
  if (process.env.ORACLE_MEMBERS) {
    // class methods (and arrow-function properties) instead of top-level exports
    for (const st of sf.statements) {
      if (!ts.isClassDeclaration(st) || !st.name) continue;
      for (const m of st.members) {
        const isFn = ts.isMethodDeclaration(m) ||
          (ts.isPropertyDeclaration(m) && m.initializer && (ts.isArrowFunction(m.initializer) || ts.isFunctionExpression(m.initializer)));
        if (!isFn || !m.name || !ts.isIdentifier(m.name)) continue;
        candidates.push({ name: m.name.text, parent: st.name.text, kind: "method", file: f, pos: m.name.getStart(sf),
                          line: sf.getLineAndCharacterOfPosition(m.name.getStart(sf)).line + 1 });
      }
    }
    continue;
  }
  for (const st of sf.statements) {
    const exported = (ts.getCombinedModifierFlags(st) & ts.ModifierFlags.Export) !== 0 ||
      (st.modifiers || []).some(m => m.kind === ts.SyntaxKind.ExportKeyword);
    if (!exported) continue;
    const add = (nameNode, kind) => {
      if (nameNode && ts.isIdentifier(nameNode))
        candidates.push({ name: nameNode.text, kind, file: f, pos: nameNode.getStart(sf),
                          line: sf.getLineAndCharacterOfPosition(nameNode.getStart(sf)).line + 1 });
    };
    if (ts.isFunctionDeclaration(st)) add(st.name, "function");
    else if (ts.isClassDeclaration(st)) add(st.name, "class");
    else if (ts.isInterfaceDeclaration(st)) add(st.name, "interface");
    else if (ts.isTypeAliasDeclaration(st)) add(st.name, "type");
    else if (ts.isEnumDeclaration(st)) add(st.name, "enum");
    else if (ts.isVariableStatement(st)) for (const d of st.declarationList.declarations) add(d.name, "const");
  }
}
// ORACLE_ONLY=Name[,Name]: check particular symbols instead of a random sample
if (process.env.ORACLE_ONLY) {
  const only = new Set(process.env.ORACLE_ONLY.split(","));
  for (let i = candidates.length - 1; i >= 0; i--) if (!only.has(candidates[i].name)) candidates.splice(i, 1);
}
for (let i = candidates.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [candidates[i], candidates[j]] = [candidates[j], candidates[i]]; }

function nodeAt(sf, pos) {
  let found = sf;
  (function visit(n) { if (pos >= n.getStart(sf) && pos < n.getEnd()) { found = n; ts.forEachChild(n, visit); } })(sf);
  return found;
}
function inImportExport(sf, pos) {
  for (let n = nodeAt(sf, pos); n; n = n.parent)
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n) || ts.isImportEqualsDeclaration(n) || ts.isExportAssignment(n)) return true;
  return false;
}
const out = [];
const t0 = Date.now();
for (const c of candidates) {
  if (out.length >= N) break;
  let found;
  try { found = ls.findReferences(c.file, c.pos); } catch (e) { continue; }
  if (!found) continue;
  const refs = new Set();
  for (const group of found) for (const r of group.references) {
    if (r.isDefinition) continue;
    const sf = program.getSourceFile(r.fileName);
    if (!sf || r.fileName.includes("node_modules")) continue;
    if (inImportExport(sf, r.textSpan.start)) continue;
    const line = sf.getLineAndCharacterOfPosition(r.textSpan.start).line + 1;
    if (r.fileName === c.file && line === c.line) continue;
    refs.add(rel(r.fileName) + ":" + line);
  }
  out.push({ name: c.name, parent: c.parent || "", kind: c.kind, file: rel(c.file), line: c.line, refs: [...refs].sort() });
}
fs.writeFileSync(outFile, JSON.stringify({ root, files: files.length, candidates: candidates.length,
  seconds: (Date.now() - t0) / 1000, symbols: out }, null, 1));
console.log(`files ${files.length}, exported candidates ${candidates.length}, sampled ${out.length}, ${(Date.now() - t0) / 1000}s`);
