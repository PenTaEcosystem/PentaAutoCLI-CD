# Spec Kanban — Human-in-the-Loop Code Modernization Workbench (`PentaAutoCLI v2`)

> **Human-in-the-Loop, Spec-Driven Module Modernization Workbench: split legacy code into DAG-clean bounded contexts, extract line-cited Spec JSON + executable test cases for human sign-off, generate code per module inside isolated git worktrees (`claude` / `agy`), and block merges unless deterministic Pre-CI Gates + Spec Acceptance pass.**

---

## Positioning & Scope / Định Vị & Phạm Vi

### Why This Workbench Exists

Rewriting a legacy system by dumping a large repository into an AI coding tool fails in predictable ways: context overflow, invented business rules, skipped edge cases, broken cross-module dependencies, and unsafe code (`eval`, hardcoded secrets, untested stubs) landing on `main`.

Instead of promising *"one-click autonomous conversion of a 50k-file ERP monolith"*, **PentaAutoCLI v2** is positioned as a **Human-in-the-Loop Spec-Driven Module Modernization Workbench** built around four strict guarantees:

1. **Bounded-Context Gate (Clean DAG Scope, 0% Token):** Before spending any AI token, `split` + Stage 1 analyze AST, imports, references, ORM/SQL tables, and dependency Strongly Connected Components (SCCs). Only **DAG-clean bounded contexts** enter automated Stage 4 code generation; **circular-dependency clusters** (`cycle_groups`) are flagged and stopped at the Spec stage (`BLOCKED_CYCLE`) until engineers split shared contracts or merge the cycle.
2. **Human-Approved Spec-as-Contract (SDD JSON SoT):** Stage 3 extracts business rules citing real legacy `file:line` spans (automatically verified against disk) plus executable input/output examples and open architectural questions. Stage 4 never runs until a human answers blocking questions and signs off (`cli.py approve` / Kanban Board), pinning the brief's SHA-256 hash.
3. **Git Worktree Isolation + Deterministic Repair Loop:** Every approved module builds in its own branch/worktree (`ai/<module>` / `wt-<module>`) with read-only context (`.readonly-context-<module>`). Failing diagnostics from gates or acceptance tests feed back to the coding CLI (`claude` / `agy`) for bounded retries; unresolved failures stay isolated on their branch (`NEEDS_HUMAN_REVIEW`).
4. **Zero-Trust Pre-CI Gate + Spec Acceptance:** Code merges into `main` (`specs/<project>/output/<project>_<stack>/`) **only** when Gate 0 (Secrets, AST SQLGlot excluding docstrings, `ast-grep`), Gate 1 (Biome v2 + GritQL), Gate 2 (real compiler/linter/`pytest`/`cargo test`/`go test`/`tsc`/`php`), and multi-language Spec Acceptance (`engine/hooks/acceptance.py`) all pass. Missing required tools fail closed by default.

### Explicit Non-Goals (Current Scope Boundaries)

- **Automatic resolution of tightly coupled circular monoliths without human decomposition:** Cyclic cores (e.g., Odoo cross-addon cycles across ORM models and controllers) are surfaced as specs & cycle diagnostics by the Bounded-Context Gate rather than blindly rebuilt into broken duplicates.
- **Full UI / XML / ACL migration without manual interface definition:** Non-code metadata (e.g., Odoo XML views, `.csv` ACLs, frontend assets) is reported in `split` (`skipped` / `unscanned_by_type`) for engineer review rather than silently ignored.
- **Runtime behavior parity without traces:** Gate 3 (`rea`) requires supplying an explicit REA evidence bundle (`--rea-evidence`).

---

## 🇬🇧 English Documentation

### 1. The 4-Step Human-in-the-Loop Workflow

```mermaid
flowchart LR
    S01["1. Static Split & DAG Check\n(cli.py split / Stage 0-2, 0% token)"] -->|DAG-clean modules| S3["2. Spec Extraction & Human Review\n(Stage 3 -> WAITING_REVIEW)"]
    S01 -->|Circular cycles| CYC["Bounded-Context Gate\n(Spec only -> BLOCKED_CYCLE)"]
    S3 -->|cli.py approve / Kanban Board| S4["3. Worktree Build\n(Stage 4: ai/<mod> + readonly ctx)"]
    S4 --> G["4. Pre-CI Gate + Acceptance\n(Stage 5 -> MERGED to main or NEEDS_HUMAN_REVIEW)"]
    G -->|Diagnostics feedback| S4
```

| Stage | Purpose | Key Files | Token Cost |
| :--- | :--- | :--- | :--- |
| **Pre-flight** | Check module split, `unscanned_by_type`, AI call estimate, and **DAG cycle groups** | `engine/core/split_report.py`, `cli.py split` | **0%** |
| **Stage 0–2** | Ingest `repos/`, run Tree-sitter / SQLGlot / Odoo AST scan, generate `graph.json` and `slices/slice_*.xml` | `engine/core/*`, `engine/slicer/repomix_slicer.py` | **0%** |
| **Stage 3** | Extract interface, line-cited rules (`file:line`), examples & open questions per chunk (with temp-file spill >20K & chunk checkpoints), pause at `WAITING_REVIEW` | `engine/spec_generator/rule_extractor.py`, `spec_store.py` | AI (`claude`/`agy`) |
| **Human Sign-Off** | Answer open questions, edit JSON if needed, and approve specs (locks `brief_sha256`) | `cli.py answer` / `approve`, Web Spec Kanban (`/board`) | **0%** |
| **Stage 4** | Enforce Bounded-Context Gate (block cycles `BLOCKED_CYCLE`, unmet deps `BLOCKED`), then run `claude` / `agy` inside `wt-<mod>` against read-only spec+slice | `engine/pipeline/module_builder.py`, `pipeline_runner.py` | AI (`claude`/`agy`) |
| **Stage 5–6** | Run Pre-CI Gate (Gates 0–3), Spec Acceptance (`acceptance.py`), commit/merge `--no-ff` to `main`, and run cross-module integration acceptance on `main` | `engine/hooks/pre_ci_gate.py`, `acceptance.py` | **0%** |

### 2. Supported Stacks & Acceptance Contract

| Stack | Key Flags | Toolchain Verification (Gate 2 + Acceptance) |
| :--- | :--- | :--- |
| **Python** | `--stack python` | AST + `ruff` + `pytest` + direct Python import acceptance |
| **Rust** | `--stack rust` | `cargo check` + `cargo test` + JSON-lines binary (`src/bin/acceptance.rs`) |
| **Golang** | `--stack golang` | `go vet` + `go test` + JSON-lines binary (`cmd/acceptance/main.go`) |
| **TypeScript** | `--stack typescript` | Biome v2 + `tsc --noEmit` (with `tsconfig.json`) + `acceptance.ts` |
| **Laravel / PHP** | `--stack laravel` | `php -l` + PHPUnit (if configured) + `acceptance/<mod>.php` |

### 3. Quickstart (CLI & Web Spec Kanban)

```powershell
# 1. Inspect how a legacy repo splits + verify DAG cleanliness before spending AI tokens
python cli.py split --repo repos/demo_multi

# 2. Run Stage 0-3 (extracts specs, then stops at WAITING_REVIEW)
python cli.py run --repo repos/demo_multi --stack python

# 3. Review open questions, answer if needed, and approve specs
python cli.py inspect --project demo_multi
python cli.py spec --project demo_multi --module zeikin
python cli.py approve --project demo_multi --all --by engineer

# 4. Resume Stage 4-6 (worktree build + Pre-CI Gate + Spec Acceptance + merge)
python cli.py run --repo repos/demo_multi --project demo_multi --stack python

# Large repos: plan the stages, cut dependency cycles, generate the app shell (all 0 token)
python cli.py plan --project demo_multi --stack python
python cli.py contract --project demo_multi --suggested --by engineer
python cli.py shell --project demo_multi --stack typescript

# Optional: run standalone Pre-CI Gate or Spec Kanban UI
python engine/hooks/pre_ci_gate.py gates/fixtures/bad_ai_output
python -m uvicorn web.server:app --port 8080   # open http://localhost:8080/board
```

### 4. Repository Layout

```text
├── cli.py                          # Workbench CLI (split, run, approve, answer, inspect, spec, finalize)
├── engine/
│   ├── core/                       # Tree-sitter, SQLGlot, Odoo AST, splitter + DAG cycle detector, split_report
│   ├── slicer/                     # Repomix XML feature slicer
│   ├── spec_generator/             # JSON spec SoT, chunked rule extractor, read-only Kanban projector
│   ├── pipeline/                   # Isolated git worktree builder & read-only context manager
│   ├── hooks/                      # Pre-CI Gate (Gates 0-3), AST SQL validator, multi-lang acceptance runner
│   ├── mcp_server.py               # MCP tools for reading/editing spec JSON (never auto-approves)
│   ├── pipeline_runner.py          # 6-stage Human-in-the-Loop orchestrator
│   └── tests/                      # Unit & integration test suite
├── gates/                          # Biome config, GritQL plugins, ast-grep rules, pass/fail fixtures
├── web/
│   ├── server.py                   # Starlette + SSE backend
│   └── static/board.html           # Spec Kanban Workbench UI
├── repos/                          # Source repositories to analyze/modernize
└── specs/                          # Per-project graph.json, slices/, modules/, cli_sessions/, output/
```

---

## 🇻🇳 Tài Liệu Tiếng Việt

### 1. Định Vị Hệ Thống

Thay vì định vị là một công cụ *“tự động dịch 100% repo monolithic 50.000 file chỉ bằng một cú bấm”*, **PentaAutoCLI v2** được chuẩn hóa thành **Nhà Máy Chuyển Hóa Module Bán Tự Động Theo Đặc Tả (Human-in-the-Loop Spec-Driven Module Modernization Workbench)**:

- **Đầu vào phù hợp nhất:** Các phân hệ nghiệp vụ / bounded context sạch đồ thị phụ thuộc (**sạch DAG**), hoặc các dịch vụ vừa/nhỏ muốn chuyển đổi ngôn ngữ & kiến trúc một cách kiểm chứng được.
- **Vận hành theo 4 bước khép kín:**
  1. **Tách Bounded Context & Kiểm tra DAG (`0% Token`):** Dùng `cli.py split` hoặc preview trên `/board` để xem bản đồ module, bảng dữ liệu, số file bị bỏ qua (test/assets/XML) và **phát hiện ngay các cụm phụ thuộc vòng**.
  2. **AI Trích Spec + Kỹ Sư Chốt Hợp Đồng (`Stage 3`):** AI bóc tách `interface`, luật nghiệp vụ kèm trích dẫn `file:dòng` thật, ca test ví dụ và câu hỏi mở vào `<module>.spec.json`. Kỹ sư trả lời câu hỏi và ký duyệt (`approve`) để khóa mã băm bản spec.
  3. **Sinh Code Cách Ly Trong Git Worktree (`Stage 4`):** **Bounded-Context Gate** chặn mọi module dính vòng phụ thuộc (`BLOCKED_CYCLE`) và module có phụ thuộc chưa merge (`BLOCKED`). Các module đạt chuẩn mới được đưa cho `claude` / `agy` viết code trong `wt-<module>` với thư mục tham chiếu **chỉ đọc** (`.readonly-context-<module>`).
  4. **Pre-CI Gate & Spec Acceptance Quyết Định Merge (`Stage 5–6`):** Mã nguồn chỉ vào `main` của `specs/<project>/output/<project>_<stack>/` khi pass toàn bộ Gate 0–2 (Secret, SQLGlot bỏ qua docstring, `ast-grep`, Biome v2, compiler & unit test) **và** bộ test chấp nhận sinh từ ví dụ trong spec; sau khi merge chạy lại kiểm thử tích hợp trên `main`.

### 2. Lệnh Thường Dùng Hàng Ngày

```powershell
# Kiểm tra chia module & cảnh báo vòng phụ thuộc DAG trước khi tốn token
python cli.py split --repo repos/demo_multi

# Chạy Stage 0-3 để sinh Spec (tự dừng ở WAITING_REVIEW chờ kỹ sư duyệt)
python cli.py run --repo repos/demo_multi --stack python

# Trả lời câu hỏi mở & duyệt spec
python cli.py answer --project demo_multi --module zeikin --q 1 --text "Raise KingakuError"
python cli.py approve --project demo_multi --all --by ky_su

# Build worktree + kiểm tra Gate/Acceptance + merge
python cli.py run --repo repos/demo_multi --project demo_multi --stack python

# Repo lớn: lập kế hoạch theo chặng, cắt vòng phụ thuộc, sinh app shell (đều 0 token)
python cli.py plan --project demo_multi --stack python
python cli.py contract --project demo_multi --suggested --by ky_su
python cli.py shell --project demo_multi --stack typescript

# Khởi động Kanban Workbench UI
python -m uvicorn web.server:app --port 8080
```
