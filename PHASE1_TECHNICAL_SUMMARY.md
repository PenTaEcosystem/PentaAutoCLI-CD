# BÁO CÁO TÓM TẮT KỸ THUẬT BƯỚC 1 (PHA 1)
## Nền Móng `PentaAutoCLI-CD v2` & Hệ Thống Pre-CI/CD Chuẩn Production AI (Biome v2 + Polyglot Gates)

**Thư mục triển khai:** `c:\Users\gooleseswsq1\Desktop\baby sight\env\lab\Ai company piline\penta-autocli-v2`  
**Trạng thái kiểm chứng:** `15/15` Unit & Integration Tests PASSED (`0` giả lập, `100%` chạy công cụ thật)

---

## 1. Những gì đã triển khai trong Bước 1

### 1.1. Khởi tạo Toolchain Pre-CI/CD cục bộ
- Clone mã nguồn `PenTaEcosystem/PentaAutoCLI-CD` vào thư mục riêng `penta-autocli-v2/`.
- Cài đặt và khóa phiên bản:
  - **`@biomejs/biome@2.6.8`** (Rust-based Formatter, Type-Aware Linter & GritQL Plugin Engine).
  - **`lefthook@2.2.2`** (Go-based Parallel Git Hook Orchestrator; đã cài `.git/hooks/pre-commit` và `.git/hooks/pre-push`).
- Kết nối trực tiếp với các công cụ đã có trên máy Windows của bạn:
  - **`ruff`** (Python linter), **`ast-grep` / `sg`** (Cross-language AST policy guard), **`cargo`** (Rust toolchain), **`go`** (Golang toolchain), **`rea` v6.9.0** (`morluto/rea`), và **`agy.EXE`** (`C:\Users\gooleseswsq1\AppData\Local\agy\bin\agy.EXE`).

### 1.2. Thiết kế Luật Chặn AI (Biome v2 + GritQL + ast-grep)
1. **`gates/biome.production.json` (Cổng Biome v2 cho mọi code Web/TS/JS/JSON/CSS/GraphQL do AI sinh ra):**
   - Bật **Type-Aware & Multi-File Domains** (`domains: { "project": "all", "types": "all" }`).
   - Chặn cứng ở mức `error`:
     - `lint/suspicious/noExplicitAny` (cấm AI dùng `any` trốn kiểu).
     - `lint/suspicious/noConsole` (cấm để sót debug log).
     - `lint/suspicious/noImportCycles` (cấm vòng lặp import giữa các module).
     - `lint/nursery/noFloatingPromises` (bắt lỗi quên `await` / `.catch()` trên Promise mà **không cần gọi `tsc`**).
     - `lint/correctness/noUnusedVariables` & `noUnusedImports`.
2. **2 Plugin GritQL tùy chỉnh (`gates/biome-plugins/`):**
   - `no-eval-dynamic.grit`: Chặn `eval(...)` và `new Function(...)`.
   - `no-placeholder-stub.grit`: Chặn `console.log(...)` và các stub `throw new Error("TODO...")` mà AI hay bỏ dở.
3. **2 Luật `ast-grep` cho Python (`sgconfig.yml` + `gates/ast-grep-rules/`):**
   - `python-no-eval.yml`: Chặn `eval($$$)` và `exec($$$)`.
   - `python-no-notimplemented-stub.yml`: Chặn `raise NotImplementedError(...)` bỏ dở trong code production.

### 1.3. Engine Điều Phối 4 Cổng Thật (`engine/hooks/pre_ci_gate.py`)
Thay thế hoàn toàn đoạn code Stage 5 giả lập (chỉ đếm file rồi in `✔ PASS` trong bản gốc) bằng `PreCIGateRunner`:
- **Gate 0 (`Secrets & Policy`):** Quét lộ khóa bí mật (`gitleaks` hoặc `builtin-secret-scanner` bắt AWS key, GitHub PAT, Private Key, hardcoded API key), kiểm tra SQL nhúng bằng `SQLGlot` và quét AST bằng `ast-grep`.
- **Gate 1 (`Biome v2`):** Chạy `biome ci --colors=off --config-path gates/biome.production.json --reporter=json` (hỗ trợ `--auto-fix` bằng `biome check --write` trước khi kiểm tra).
- **Gate 2 (`Polyglot Toolchain & Tests`):**
  - **Python:** AST syntax + `ruff check` + chạy `pytest` thật với `--basetemp` cục bộ (khắc phục lỗi `PermissionError` trên `%TEMP%` của Windows).
  - **Rust:** Chạy `cargo check` + `cargo test` thật.
  - **Go:** Chạy `go vet ./...` + `go test ./...` thật.
  - **PHP/Laravel:** Nếu máy chưa cài `php`, trả về trung thực `SKIPPED_TOOL_MISSING` (hoặc `FAIL` khi bật `--strict-tools`), **tuyệt đối không in fake PASS**.
- **Gate 3 (`Behavior Parity - REA`):** Kiểm tra sẵn sàng CLI `rea` và xác thực cấu trúc `REA Evidence bundle` khi chạy chế độ Reverse/Migration.
- **Tích hợp `engine/pipeline_runner.py`:** Nếu bất kỳ cổng nào `FAIL`, pipeline lập tức **khóa Stage 6 (không `git add` / `git commit`)** và xuất chuỗi `failed_diagnostics_prompt` gọn (≤ 40 dòng) để chuẩn bị cho vòng lặp Agent tự sửa ở Pha 2.

---

## 2. Kết quả Output Thực Tế Đã Kiểm Chứng

### 2.1. Chạy cổng Pre-CI/CD trên mẫu code AI lỗi (`gates/fixtures/bad_ai_output`)
Lệnh:
```powershell
python engine/hooks/pre_ci_gate.py gates/fixtures/bad_ai_output
```
Kết quả thực tế (`Exit Code = 1 -> FAIL`, chặn đủ 16 lỗi ở cả 3 cổng):
```text
                                          Pre-CI/CD Production AI Gate -> FAIL
┌─────────────────────────────┬──────────────────┬────────────────────────────┬──────────┬─────────────────────────────┐
│ Gate                        │ Status           │ Tool(s)                    │     Time │ Summary                     │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 0: Secrets & Policy    │ FAIL             │ builtin-secret-scanner,    │    68 ms │ Blocked 4 security/policy   │
│                             │                  │ sqlglot, ast-grep          │          │ issue(s)                    │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 1: Biome v2            │ FAIL             │ biome-v2                   │   160 ms │ FAIL: 9 Biome/GritQL        │
│                             │                  │                            │          │ error(s) across 1 file(s)   │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 2: Polyglot Toolchain  │ FAIL             │ python-ast, ruff, pytest   │ 10757 ms │ FAIL: 3 toolchain/test      │
│ & Tests                     │                  │                            │          │ failure(s)                  │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 3: Behavior Parity     │ SKIPPED_NO_FILES │ rea                        │    15 ms │ No REA evidence bundle      │
│ (REA)                       │                  │                            │          │ supplied (REA CLI ready)    │
└─────────────────────────────┴──────────────────┴────────────────────────────┴──────────┴─────────────────────────────┘

Blocked Diagnostics (Agent Feedback):
[gate_0] bad_worker.py:1 (secret/aws-access-key): Potential hardcoded secret matched pattern 'aws-access-key'.
[gate_0] bad_worker.py (sqlglot/invalid-sql): SQLGlot error: Expected table name but got WHERE | Query: SELECT FROM WHERE GROUP BY
[gate_0] bad_worker.py:6 (ast-grep/python-no-eval-exec): Production AI Gate: Dynamic eval()/exec() is prohibited in generated Python code.
[gate_0] bad_worker.py:10 (ast-grep/python-no-notimplemented-stub): Production AI Gate: Remove NotImplementedError placeholder stub before CI/CD.
[gate_1] bad_service.ts:5 (lint/suspicious/noExplicitAny): Unexpected any. Specify a different type.
[gate_1] bad_service.ts:7 (plugin): Production AI Gate: Remove debug console.log() before CI/CD.
[gate_1] bad_service.ts:8 (plugin): Production AI Gate: eval() is prohibited.
[gate_1] bad_service.ts:10 (plugin): Production AI Gate: Placeholder TODO error must be implemented.
[gate_1] bad_service.ts:6 (lint/correctness/noUnusedVariables): This variable unusedTemp is unused.
[gate_1] bad_service.ts:7 (lint/suspicious/noConsole): Don't use console.
[gate_1] bad_service.ts:8 (lint/security/noGlobalEval): Do not use eval().
[gate_1] bad_service.ts:9 (lint/nursery/noFloatingPromises): A "floating" Promise was found...
[gate_1] bad_service.ts (format): File content differs from formatting output
[gate_2] bad_worker.py:5 (ruff/F841): Local variable `bad_sql` is assigned to but never used
[gate_2] bad_worker.py:6 (ruff/S307): Use of possibly insecure function; consider using `ast.literal_eval`
[gate_2] pytest (pytest/test-failure): test_bad_worker.py:2: AssertionError (assert 1 == 2)
```

### 2.2. Chạy cổng Pre-CI/CD trên mẫu code đạt chuẩn (`gates/fixtures/clean_production_output`)
Lệnh:
```powershell
python engine/hooks/pre_ci_gate.py gates/fixtures/clean_production_output
```
Kết quả thực tế (`Exit Code = 0 -> PASS`):
```text
                                          Pre-CI/CD Production AI Gate -> PASS
┌─────────────────────────────┬──────────────────┬────────────────────────────┬──────────┬─────────────────────────────┐
│ Gate                        │ Status           │ Tool(s)                    │     Time │ Summary                     │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 0: Secrets & Policy    │ PASS             │ builtin-secret-scanner,    │    62 ms │ Passed across 3 file(s)     │
│                             │                  │ sqlglot, ast-grep          │          │ (builtin-secret-scanner,    │
│                             │                  │                            │          │ sqlglot, ast-grep)          │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 1: Biome v2            │ PASS             │ biome-v2                   │   169 ms │ PASS: Checked 1 file(s)     │
│                             │                  │                            │          │ with Biome v2 + GritQL      │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 2: Polyglot Toolchain  │ PASS             │ python-ast, ruff, pytest   │ 11339 ms │ 2 passed in 0.06s           │
│ & Tests                     │                  │                            │          │                             │
├─────────────────────────────┼──────────────────┼────────────────────────────┼──────────┼─────────────────────────────┤
│ Gate 3: Behavior Parity     │ SKIPPED_NO_FILES │ rea                        │    18 ms │ No REA evidence bundle      │
│ (REA)                       │                  │                            │          │ supplied (REA CLI ready)    │
└─────────────────────────────┴──────────────────┴────────────────────────────┴──────────┴─────────────────────────────┘
```

### 2.3. Kết quả chạy toàn bộ Bộ Kiểm Thử (`15/15 PASSED`)
```text
tests\test_hook_runner.py::test_syntax_validator_pass PASSED             [  6%]
tests\test_hook_runner.py::test_syntax_validator_fail PASSED             [ 13%]
tests\test_hook_runner.py::test_sql_validator_pass PASSED                [ 20%]
tests\test_hook_runner.py::test_sql_validator_fail PASSED                [ 26%]
tests\test_pre_ci_gate.py::test_biome_v2_blocks_ai_antipatterns PASSED   [ 33%]
tests\test_pre_ci_gate.py::test_biome_v2_passes_clean_typescript PASSED  [ 40%]
tests\test_pre_ci_gate.py::test_gate0_blocks_hardcoded_secret_bad_sql_and_ast_eval PASSED [ 46%]
tests\test_pre_ci_gate.py::test_gate2_python_ruff_and_pytest_pass_and_fail PASSED [ 53%]
tests\test_pre_ci_gate.py::test_gate2_rust_real_cargo_test_offline PASSED [ 60%]
tests\test_pre_ci_gate.py::test_gate2_php_missing_tool_never_fakes_pass PASSED [ 66%]
tests\test_repomix_slicer.py::test_repomix_slicer PASSED                 [ 73%]
tests\test_spec_generator.py::test_spec_generator_jinja PASSED           [ 80%]
tests\test_sqlglot_scanner.py::test_sqlglot_parse_query PASSED           [ 86%]
tests\test_sqlglot_scanner.py::test_sqlglot_parse_schema PASSED          [ 93%]
tests\test_tree_sitter_scanner.py::test_tree_sitter_scan_python_file PASSED [100%]
============================= 15 passed in 25.44s =============================
```

---

## 3. Bước tiếp theo (Pha 2 & Pha 3)
1. **Pha 2 — Git Worktree Isolation + Vòng lặp Tự Sửa (Self-Healing) & Revert 1 chạm:**
   - Đưa mỗi khối CLI chạy vào một `git worktree` riêng biệt, tự động lấy `failed_diagnostics_prompt` từ Bước 1 đẩy ngược vào `agy` để sửa lỗi (tối đa 3 vòng) và cung cấp lệnh `revert` từng module độc lập.
2. **Pha 3 — Product-First Calibration Wizard:**
   - Thêm bước hỏi định hướng theo **loại sản phẩm & ưu tiên kinh doanh** (thay vì bắt chọn ngôn ngữ) trên CLI và Web UI trước khi khóa `spec_<module>.md`.
