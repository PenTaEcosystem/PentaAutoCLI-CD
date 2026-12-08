"""
Deterministic Multi-Repo App Shell & DDL Schema Generator (Stage 3 — 0% AI Token).

Generates a runnable, Biome v2 + strict-tsc compliant TypeScript App Shell (`app_shell/`)
inside any migrated TypeScript output repository (`specs/<project>/output/<project>_ts/`):
  - `schema_registry.ts`: All SQLGlot DDL tables from `graph.json` with column metadata,
    SQLite/PostgreSQL CREATE TABLE emitter, and runtime payload validator.
  - `module_registry.ts`: Auto-discovered catalog of every merged migrated module and a
    real subprocess/direct dispatcher to each module's verified `acceptance.ts` entry.
  - `server.ts`: Zero-dependency `node:http` REST server exposing `/health`, `/api/modules`,
    `/api/schema`, `/api/schema/:table`, `/api/schema/:table/validate`, and `/api/invoke/:module/:entry`.
  - `app_shell.test.ts`: Real end-to-end HTTP integration tests verifying live schema & module dispatch.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    from engine.evals.harness_eval import STACK_SESSION_DIR
    from engine.spec_generator.spec_store import load_contracts
except ImportError:
    from evals.harness_eval import STACK_SESSION_DIR
    from spec_generator.spec_store import load_contracts


def _to_pascal(name: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", name) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "Entity"


def _sql_to_ts_type(sql_type: str) -> str:
    t = (sql_type or "").upper()
    if any(k in t for k in ("INT", "BIGINT", "SMALLINT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE", "REAL")):
        return "number"
    if "BOOL" in t:
        return "boolean"
    if "JSON" in t:
        return "Record<string, unknown> | unknown[]"
    return "string"


def _sql_to_pg_type(sql_type: str) -> str:
    t = (sql_type or "").upper()
    mapping = {
        "BIGINT": "BIGINT",
        "INTEGER": "INTEGER",
        "INT": "INTEGER",
        "SMALLINT": "SMALLINT",
        "STRING": "VARCHAR(255)",
        "VARCHAR": "VARCHAR(255)",
        "TEXT": "TEXT",
        "BOOLEAN": "BOOLEAN",
        "BOOL": "BOOLEAN",
        "DATETIME": "TIMESTAMPTZ",
        "TIMESTAMP": "TIMESTAMPTZ",
        "DATE": "DATE",
        "JSON": "JSONB",
        "JSONB": "JSONB",
        "FLOAT": "DOUBLE PRECISION",
        "DECIMAL": "NUMERIC",
        "UUID": "UUID",
        "BINARY": "BYTEA",
    }
    return mapping.get(t, "TEXT")


def _discover_merged_modules(project_dir: Path, output_dir: Path, stack: str) -> list[dict[str, Any]]:
    sdir = project_dir / STACK_SESSION_DIR.get(stack, f"cli_sessions_{stack}")
    if not sdir.is_dir():
        sdir = project_dir / "cli_sessions"
    sessions: dict[str, dict[str, Any]] = {}
    if sdir.is_dir():
        for sf in sorted(sdir.glob("cli_*.json")):
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("status") == "MERGED":
                mod = str(data.get("module") or sf.stem.removeprefix("cli_"))
                sessions[mod] = data

    modules: list[dict[str, Any]] = []
    for child in sorted(output_dir.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name == "app_shell":
            continue
        if not (child / "tsconfig.json").is_file():
            continue
        name = child.name
        sess = sessions.get(name, {})
        spec_file = project_dir / "modules" / f"{name}.spec.json"
        entries: list[str] = []
        sample_example: dict[str, Any] | None = None
        if spec_file.is_file():
            try:
                spec_data = json.loads(spec_file.read_text(encoding="utf-8"))
                entries = [
                    str(it.get("name"))
                    for it in (spec_data.get("interface") or [])
                    if isinstance(it, dict) and it.get("name")
                ]
                for rule in spec_data.get("rules") or []:
                    for ex in rule.get("examples") or []:
                        if (
                            isinstance(ex, dict)
                            and ex.get("entry")
                            and isinstance(ex.get("input"), dict)
                            and isinstance(ex.get("expected"), dict)
                            and "value" in ex["expected"]
                            and ex["expected"].get("error") is None
                        ):
                            sample_example = {
                                "entry": str(ex["entry"]),
                                "input": ex["input"],
                                "expected": ex["expected"]["value"],
                            }
                            break
                    if sample_example:
                        break
            except (OSError, ValueError):
                entries = []
        modules.append({
            "module": name,
            "hasAcceptance": (child / "acceptance.ts").is_file(),
            "entries": entries,
            "model": str(sess.get("model") or "migrated"),
            "contracts": sorted((sess.get("contracts") or {}).keys()),
            "sampleExample": sample_example,
        })
    return modules


def _render_schema_registry_ts(tables: dict[str, Any]) -> str:
    table_names = sorted(tables.keys())
    lines: list[str] = [
        "export interface ColumnSchema {",
        "  readonly name: string;",
        "  readonly sqlType: string;",
        "  readonly pgType: string;",
        "  readonly tsType: string;",
        "  readonly pk: boolean;",
        "}",
        "",
        "export interface TableSchema {",
        "  readonly name: string;",
        "  readonly columns: readonly ColumnSchema[];",
        "}",
        "",
        "export interface ValidationIssue {",
        "  readonly column: string;",
        "  readonly message: string;",
        "}",
        "",
        "export interface RecordValidationResult {",
        "  readonly valid: boolean;",
        "  readonly table: string;",
        "  readonly issues: readonly ValidationIssue[];",
        "}",
        "",
    ]

    for tname in table_names:
        tdef = tables[tname] or {}
        cols = tdef.get("columns") or []
        iface = f"{_to_pascal(tname)}Row"
        lines.append(f"export interface {iface} {{")
        seen: set[str] = set()
        for col in cols:
            cname = str(col.get("name") or "").strip()
            if not cname or cname in seen:
                continue
            seen.add(cname)
            ts_t = _sql_to_ts_type(str(col.get("type") or "STRING"))
            opt = "" if col.get("pk") else "?"
            safe_key = cname if re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", cname) else json.dumps(cname)
            lines.append(f"  {safe_key}{opt}: {ts_t} | null;")
        lines.append("}")
        lines.append("")

    lines.append("export const DATABASE_SCHEMA: Readonly<Record<string, TableSchema>> = {")
    for tname in table_names:
        tdef = tables[tname] or {}
        cols = tdef.get("columns") or []
        lines.append(f"  {json.dumps(tname)}: {{")
        lines.append(f"    name: {json.dumps(tname)},")
        lines.append("    columns: [")
        seen = set()
        for col in cols:
            cname = str(col.get("name") or "").strip()
            if not cname or cname in seen:
                continue
            seen.add(cname)
            st = str(col.get("type") or "STRING").upper()
            pg = _sql_to_pg_type(st)
            ts_t = _sql_to_ts_type(st)
            pk = "true" if col.get("pk") else "false"
            lines.append(
                f"      {{ name: {json.dumps(cname)}, sqlType: {json.dumps(st)}, "
                f"pgType: {json.dumps(pg)}, tsType: {json.dumps(ts_t)}, pk: {pk} }},"
            )
        lines.append("    ],")
        lines.append("  },")
    lines.append("};")
    lines.append("")
    lines.extend([
        "export function listTables(): string[] {",
        "  return Object.keys(DATABASE_SCHEMA);",
        "}",
        "",
        "export function getTableSchema(tableName: string): TableSchema | undefined {",
        "  return Object.hasOwn(DATABASE_SCHEMA, tableName) ? DATABASE_SCHEMA[tableName] : undefined;",
        "}",
        "",
        "export function buildCreateTableSql(tableName: string): string | null {",
        "  const schema = getTableSchema(tableName);",
        "  if (!schema) {",
        "    return null;",
        "  }",
        "  const colDefs = schema.columns.map((col) => {",
        '    const pkClause = col.pk ? " PRIMARY KEY" : "";',
        '    return `  "${col.name}" ${col.pgType}${pkClause}`;',
        "  });",
        '  return `CREATE TABLE IF NOT EXISTS "${schema.name}" (\\n${colDefs.join(",\\n")}\\n);`;',
        "}",
        "",
        "function isColumnValueValid(expectedTsType: string, value: unknown): boolean {",
        "  if (value === null || value === undefined) {",
        "    return true;",
        "  }",
        '  if (expectedTsType === "number") {',
        '    return typeof value === "number" && Number.isFinite(value);',
        "  }",
        '  if (expectedTsType === "boolean") {',
        '    return typeof value === "boolean";',
        "  }",
        '  if (expectedTsType === "string") {',
        '    return typeof value === "string";',
        "  }",
        '  return typeof value === "object";',
        "}",
        "",
        "export function validateTableRecord(",
        "  tableName: string,",
        "  payload: Record<string, unknown>,",
        "): RecordValidationResult {",
        "  const schema = getTableSchema(tableName);",
        "  if (!schema) {",
        "    return {",
        "      valid: false,",
        "      table: tableName,",
        '      issues: [{ column: "*", message: `Unknown DDL table: ${tableName}` }],',
        "    };",
        "  }",
        "  const columnMap = new Map(schema.columns.map((c) => [c.name, c]));",
        "  const issues: ValidationIssue[] = [];",
        "  for (const [key, value] of Object.entries(payload)) {",
        "    const col = columnMap.get(key);",
        "    if (!col) {",
        '      issues.push({ column: key, message: `Unknown column "${key}" on table "${tableName}"` });',
        "      continue;",
        "    }",
        "    if (!isColumnValueValid(col.tsType, value)) {",
        "      issues.push({",
        "        column: key,",
        '        message: `Column "${key}" expects ${col.tsType} (${col.sqlType})`,',
        "      });",
        "    }",
        "  }",
        "  return { valid: issues.length === 0, table: tableName, issues };",
        "}",
        "",
    ])
    return "\n".join(lines)


def _render_module_registry_ts(project: str, modules: list[dict[str, Any]], active_contracts: int) -> str:
    lines: list[str] = [
        'import { spawn } from "node:child_process";',
        'import { existsSync } from "node:fs";',
        'import { resolve } from "node:path";',
        "",
        "export interface MigratedModuleMeta {",
        "  readonly module: string;",
        "  readonly hasAcceptance: boolean;",
        "  readonly entries: readonly string[];",
        "  readonly model: string;",
        "  readonly contracts: readonly string[];",
        "}",
        "",
        "export interface ModuleInvokeResult {",
        "  readonly ok: boolean;",
        "  readonly value?: unknown;",
        "  readonly error?: string;",
        "}",
        "",
        f"export const PROJECT_NAME = {json.dumps(project)};",
        f"export const ACTIVE_CONTRACTS_COUNT = {active_contracts};",
        "",
        "export const MIGRATED_MODULES: readonly MigratedModuleMeta[] = [",
    ]
    for m in modules:
        lines.append("  {")
        lines.append(f"    module: {json.dumps(m['module'])},")
        lines.append(f"    hasAcceptance: {'true' if m['hasAcceptance'] else 'false'},")
        lines.append(f"    entries: {json.dumps(m['entries'])},")
        lines.append(f"    model: {json.dumps(m['model'])},")
        lines.append(f"    contracts: {json.dumps(m['contracts'])},")
        lines.append("  },")
    lines.extend([
        "];",
        "",
        "const MODULE_INDEX = new Map(MIGRATED_MODULES.map((item) => [item.module, item]));",
        "",
        "export function getMigratedModule(moduleName: string): MigratedModuleMeta | undefined {",
        "  return MODULE_INDEX.get(moduleName);",
        "}",
        "",
        "export function invokeModuleEntry(",
        "  repoRoot: string,",
        "  moduleName: string,",
        "  entry: string,",
        "  input: Record<string, unknown>,",
        "): Promise<ModuleInvokeResult> {",
        "  const meta = getMigratedModule(moduleName);",
        "  if (!meta) {",
        '    return Promise.resolve({ ok: false, error: `Unknown migrated module: ${moduleName}` });',
        "  }",
        "  if (!meta.hasAcceptance) {",
        "    return Promise.resolve({",
        "      ok: false,",
        '      error: `Module "${moduleName}" exposes library exports only (no acceptance runner)`,',
        "    });",
        "  }",
        '  const scriptPath = resolve(repoRoot, moduleName, "acceptance.ts");',
        "  if (!existsSync(scriptPath)) {",
        '    return Promise.resolve({ ok: false, error: `Missing acceptance entry: ${scriptPath}` });',
        "  }",
        "  return new Promise((resolvePromise) => {",
        "    const child = spawn(",
        "      process.execPath,",
        '      ["--experimental-strip-types", "--no-warnings", scriptPath],',
        '      { cwd: repoRoot, stdio: ["pipe", "pipe", "pipe"] },',
        "    );",
        '    let stdout = "";',
        '    let stderr = "";',
        '    child.stdout.on("data", (chunk: Buffer) => {',
        '      stdout += chunk.toString("utf-8");',
        "    });",
        '    child.stderr.on("data", (chunk: Buffer) => {',
        '      stderr += chunk.toString("utf-8");',
        "    });",
        '    child.on("error", (err: Error) => {',
        "      resolvePromise({ ok: false, error: err.message });",
        "    });",
        '    child.on("close", (code: number | null) => {',
        "      const firstLine = stdout",
        '        .split(/\\r?\\n/)',
        "        .map((ln) => ln.trim())",
        "        .find((ln) => ln.length > 0);",
        "      if (!firstLine) {",
        "        resolvePromise({",
        "          ok: false,",
        '          error: stderr.trim() || `Module runner exited with code ${code ?? -1}`,',
        "        });",
        "        return;",
        "      }",
        "      try {",
        "        const parsed = JSON.parse(firstLine) as Record<string, unknown>;",
        '        if (typeof parsed.error === "string") {',
        "          resolvePromise({ ok: false, error: parsed.error });",
        "          return;",
        "        }",
        "        resolvePromise({ ok: true, value: parsed.value });",
        "      } catch {",
        '        resolvePromise({ ok: false, error: `Invalid JSON output: ${firstLine}` });',
        "      }",
        "    });",
        '    child.stdin.write(`${JSON.stringify({ id: "http-1", entry, input })}\\n`);',
        "    child.stdin.end();",
        "  });",
        "}",
        "",
    ])
    return "\n".join(lines)


def _render_server_ts() -> str:
    return '''import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  ACTIVE_CONTRACTS_COUNT,
  getMigratedModule,
  invokeModuleEntry,
  MIGRATED_MODULES,
  PROJECT_NAME,
} from "./module_registry.ts";
import {
  buildCreateTableSql,
  getTableSchema,
  listTables,
  validateTableRecord,
} from "./schema_registry.ts";

const DEFAULT_REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function sendJson(res: ServerResponse, statusCode: number, body: unknown): void {
  const payload = JSON.stringify(body);
  res.writeHead(statusCode, {
    "content-type": "application/json; charset=utf-8",
    "content-length": String(Buffer.byteLength(payload)),
  });
  res.end(payload);
}

function readJsonBody(req: IncomingMessage): Promise<Record<string, unknown>> {
  return new Promise((resolvePromise, rejectPromise) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("error", rejectPromise);
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf-8").trim();
      if (!raw) {
        resolvePromise({});
        return;
      }
      try {
        const parsed: unknown = JSON.parse(raw);
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
          rejectPromise(new Error("Request body must be a JSON object"));
          return;
        }
        resolvePromise(parsed as Record<string, unknown>);
      } catch {
        rejectPromise(new Error("Malformed JSON body"));
      }
    });
  });
}

function handleGetRoute(pathname: string, res: ServerResponse): boolean {
  if (pathname === "/health") {
    sendJson(res, 200, {
      status: "ok",
      project: PROJECT_NAME,
      mergedModules: MIGRATED_MODULES.length,
      ddlTables: listTables().length,
      activeContracts: ACTIVE_CONTRACTS_COUNT,
    });
    return true;
  }
  if (pathname === "/api/modules") {
    sendJson(res, 200, { count: MIGRATED_MODULES.length, modules: MIGRATED_MODULES });
    return true;
  }
  if (pathname === "/api/schema") {
    const tables = listTables();
    sendJson(res, 200, { count: tables.length, tables });
    return true;
  }
  if (pathname.startsWith("/api/schema/")) {
    const tableName = decodeURIComponent(pathname.slice("/api/schema/".length));
    const schema = getTableSchema(tableName);
    if (!schema) {
      sendJson(res, 404, { error: `Unknown table: ${tableName}` });
      return true;
    }
    sendJson(res, 200, { schema, ddl: buildCreateTableSql(tableName) });
    return true;
  }
  if (pathname.startsWith("/api/modules/")) {
    const modName = decodeURIComponent(pathname.slice("/api/modules/".length));
    const meta = getMigratedModule(modName);
    if (!meta) {
      sendJson(res, 404, { error: `Unknown module: ${modName}` });
      return true;
    }
    sendJson(res, 200, meta);
    return true;
  }
  return false;
}

async function handlePostRoute(
  pathname: string,
  req: IncomingMessage,
  res: ServerResponse,
  repoRoot: string,
): Promise<boolean> {
  const validateMatch = /^\\/api\\/schema\\/([^/]+)\\/validate$/.exec(pathname);
  if (validateMatch) {
    const tableName = decodeURIComponent(validateMatch[1] ?? "");
    const body = await readJsonBody(req);
    const result = validateTableRecord(tableName, body);
    sendJson(res, result.valid ? 200 : 422, result);
    return true;
  }
  const invokeMatch = /^\\/api\\/invoke\\/([^/]+)\\/([^/]+)$/.exec(pathname);
  if (invokeMatch) {
    const modName = decodeURIComponent(invokeMatch[1] ?? "");
    const entry = decodeURIComponent(invokeMatch[2] ?? "");
    const body = await readJsonBody(req);
    const result = await invokeModuleEntry(repoRoot, modName, entry, body);
    sendJson(res, result.ok ? 200 : 400, result);
    return true;
  }
  return false;
}

async function dispatchRequest(
  req: IncomingMessage,
  res: ServerResponse,
  repoRoot: string,
): Promise<void> {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  if (req.method === "GET" && handleGetRoute(url.pathname, res)) {
    return;
  }
  if (req.method === "POST" && (await handlePostRoute(url.pathname, req, res, repoRoot))) {
    return;
  }
  sendJson(res, 404, { error: `Route not found: ${req.method ?? "GET"} ${url.pathname}` });
}

export function createAppShellServer(repoRoot: string = DEFAULT_REPO_ROOT): Server {
  return createServer((req, res) => {
    void dispatchRequest(req, res, repoRoot).catch((err: unknown) => {
      const message = err instanceof Error ? err.message : "Internal error";
      sendJson(res, 400, { error: message });
    });
  });
}
'''


def _render_app_shell_test_ts(modules: list[dict[str, Any]], sample_table: str | None) -> str:
    live_probes = [
        m for m in modules if m.get("hasAcceptance") and m.get("sampleExample")
    ][:3]
    lines: list[str] = [
        'import assert from "node:assert/strict";',
        'import type { AddressInfo } from "node:net";',
        'import { after, before, describe, it } from "node:test";',
        'import { ACTIVE_CONTRACTS_COUNT, MIGRATED_MODULES } from "./module_registry.ts";',
        'import { buildCreateTableSql, listTables, validateTableRecord } from "./schema_registry.ts";',
        'import { createAppShellServer } from "./server.ts";',
        "",
        'describe("App Shell Integration", () => {',
        "  const server = createAppShellServer();",
        '  let baseUrl = "";',
        "",
        "  before(async () => {",
        "    await new Promise<void>((resolvePromise) => {",
        '      server.listen(0, "127.0.0.1", () => {',
        "        const addr = server.address() as AddressInfo;",
        "        baseUrl = `http://127.0.0.1:${addr.port}`;",
        "        resolvePromise();",
        "      });",
        "    });",
        "  });",
        "",
        "  after(async () => {",
        "    await new Promise<void>((resolvePromise) => server.close(() => resolvePromise()));",
        "  });",
        "",
        '  it("serves /health with real migrated module and DDL table counts", async () => {',
        "    const res = await fetch(`${baseUrl}/health`);",
        "    assert.equal(res.status, 200);",
        "    const body = (await res.json()) as Record<string, unknown>;",
        '    assert.equal(body.status, "ok");',
        "    assert.equal(body.mergedModules, MIGRATED_MODULES.length);",
        "    assert.equal(body.ddlTables, listTables().length);",
        "    assert.equal(body.activeContracts, ACTIVE_CONTRACTS_COUNT);",
        "  });",
        "",
        '  it("lists all migrated modules via GET /api/modules", async () => {',
        "    const res = await fetch(`${baseUrl}/api/modules`);",
        "    assert.equal(res.status, 200);",
        "    const body = (await res.json()) as { count: number; modules: unknown[] };",
        "    assert.equal(body.count, MIGRATED_MODULES.length);",
        "  });",
        "",
    ]
    if sample_table:
        lines.extend([
            f'  it("serves DDL schema and validates records for {sample_table}", async () => {{',
            f"    const sql = buildCreateTableSql({json.dumps(sample_table)});",
            '    assert.ok(sql?.includes("CREATE TABLE IF NOT EXISTS"));',
            f"    const res = await fetch(`${{baseUrl}}/api/schema/{sample_table}`);",
            "    assert.equal(res.status, 200);",
            "    const body = (await res.json()) as { schema: { name: string }; ddl: string };",
            f"    assert.equal(body.schema.name, {json.dumps(sample_table)});",
            '    assert.ok(body.ddl.includes("CREATE TABLE"));',
            f"    const invalid = validateTableRecord({json.dumps(sample_table)}, {{ __nonexistent_col__: 1 }});",
            "    assert.equal(invalid.valid, false);",
            f"    const postRes = await fetch(`${{baseUrl}}/api/schema/{sample_table}/validate`, {{",
            '      method: "POST",',
            '      headers: { "content-type": "application/json" },',
            "      body: JSON.stringify({ __nonexistent_col__: 1 }),",
            "    });",
            "    assert.equal(postRes.status, 422);",
            "  });",
            "",
        ])
    for probe in live_probes:
        mod_name = probe["module"]
        ex = probe["sampleExample"]
        entry = ex["entry"]
        inp_json = json.dumps(ex["input"])
        exp_json = json.dumps(ex["expected"])
        lines.extend([
            f'  it("invokes migrated {mod_name}.{entry} live over HTTP", async () => {{',
            "    const res = await fetch(",
            f"      `${{baseUrl}}/api/invoke/{mod_name}/{entry}`,",
            "      {",
            '        method: "POST",',
            '        headers: { "content-type": "application/json" },',
            f"        body: JSON.stringify({inp_json}),",
            "      },",
            "    );",
            "    assert.equal(res.status, 200);",
            "    const body = (await res.json()) as { ok: boolean; value: unknown };",
            "    assert.equal(body.ok, true);",
            f"    assert.deepEqual(body.value, {exp_json});",
            "  });",
            "",
        ])
    lines.append("});")
    lines.append("")
    return "\n".join(lines)


def generate_typescript_app_shell(
    project_dir: Path,
    output_dir: Path,
    stack: str = "typescript",
) -> dict[str, Any]:
    """Generate a deterministic, runnable TypeScript App Shell + DDL Schema Registry inside `output_dir/app_shell/`."""
    project_dir = project_dir.resolve()
    output_dir = output_dir.resolve()
    graph_file = project_dir / "graph.json"
    if not graph_file.is_file():
        raise FileNotFoundError(f"Missing graph.json at {graph_file}")
    graph = json.loads(graph_file.read_text(encoding="utf-8"))
    tables = (graph.get("database") or {}).get("tables") or {}
    contracts = load_contracts(project_dir)
    active_contracts = sum(len(v) for v in contracts.values())
    modules = _discover_merged_modules(project_dir, output_dir, stack)

    shell_dir = output_dir / "app_shell"
    shell_dir.mkdir(parents=True, exist_ok=True)
    sample_table = "accounts" if "accounts" in tables else (min(tables.keys()) if tables else None)

    tsconfig = {
        "compilerOptions": {
            "target": "ES2022",
            "module": "NodeNext",
            "moduleResolution": "NodeNext",
            "strict": True,
            "noEmit": True,
            "allowImportingTsExtensions": True,
            "verbatimModuleSyntax": True,
            "types": ["node"],
        },
        "include": ["./**/*.ts"],
    }
    package_json = {
        "name": f"{project_dir.name}-app-shell",
        "version": "1.0.0",
        "private": True,
        "type": "module",
        "scripts": {
            "test": "node --experimental-strip-types --test ./app_shell.test.ts",
        },
    }

    written: list[str] = []
    files_to_write = {
        "package.json": json.dumps(package_json, indent=2) + "\n",
        "tsconfig.json": json.dumps(tsconfig, indent=2) + "\n",
        "schema_registry.ts": _render_schema_registry_ts(tables),
        "module_registry.ts": _render_module_registry_ts(project_dir.name, modules, active_contracts),
        "server.ts": _render_server_ts(),
        "app_shell.test.ts": _render_app_shell_test_ts(modules, sample_table),
    }
    for fname, content in files_to_write.items():
        (shell_dir / fname).write_text(content, encoding="utf-8", newline="\n")
        written.append(f"app_shell/{fname}")

    return {
        "project": project_dir.name,
        "shell_dir": str(shell_dir),
        "ddl_tables": len(tables),
        "merged_modules": len(modules),
        "active_contracts": active_contracts,
        "files": written,
    }
