# ⚡ Autonomous Multi-CLI Migration & Modernization Engine
> **Next-Generation Zero-Token Pre-Processing, Spec-Driven Development (SDD), and Multi-Stack Autonomous AI Architecture Transformation (Rust, Laravel, TypeScript, Golang, Python).**

---

## 📑 Table of Contents / Mục Lục

1. [English Documentation](#-english-documentation)
   - [1. Executive Overview](#1-executive-overview)
   - [2. Core Operating Principles](#2-core-operating-principles)
   - [3. The 6-Stage Autonomous Pipeline](#3-the-6-stage-autonomous-pipeline)
   - [4. Multi-Stack Target Architecture](#4-multi-stack-target-architecture)
   - [5. Engine Component Breakdown](#5-engine-component-breakdown)
   - [6. Real-Time Web Dashboard & SSE Streaming](#6-real-time-web-dashboard--sse-streaming)
   - [7. Installation & Quickstart](#7-installation--quickstart)
   - [8. Repository Directory Structure](#8-repository-directory-structure)
2. [Tài Liệu Tiếng Việt](#-tài-liệu-tiếng-việt)
   - [1. Tổng Quan Hệ Thống](#1-tổng-quan-hệ-thống)
   - [2. Nguyên Lý Hoạt Động Cốt Lõi](#2-nguyên-lý-hoạt-động-cốt-lõi)
   - [3. Quy Trình 6 Giai Đoạn Tự Động](#3-quy-trình-6-giai-đoạn-tự-động)
   - [4. Ngăn Xếp Đích Đa Ngôn Ngữ](#4-ngăn-xếp-đích-đa-ngôn-ngữ)
   - [5. Phân Tích Các Module Thành Phần Trong Engine](#5-phân-tích-các-module-thành-phần-trong-engine)
   - [6. Giao Diện Web Dashboard Thời Gian Thực](#6-giao-diện-web-dashboard-thời-gian-thực)
   - [7. Hướng Dẫn Cài Đặt & Sử Dụng](#7-hướng-dẫn-cài-đặt--sử-dụng)
   - [8. Cấu Trúc Thư Mục Dự Án](#8-cấu-trúc-thư-mục-dự-án)

---

# 🇬🇧 English Documentation

## 1. Executive Overview

The **Autonomous Multi-CLI Migration Engine** is a high-throughput, token-economic platform built to modernize legacy monolithic applications (such as Odoo, modular Laravel monoliths, and legacy Python/PHP systems) into clean, modern architectures—including **Rust (Axum + Tokio)**, **Laravel 11 REST API**, **Golang (Gin + GORM)**, and **TypeScript Clean Architecture**.

Legacy system migration with LLMs often suffers from three failure modes:
1. **Context Window Exhaustion & Hallucination:** Feeding massive codebases (10,000–50,000+ files) directly into LLM prompts burns millions of tokens and causes severe context drift.
2. **Quota Depletion:** Constant back-and-forth prompt iterations hit provider rate limits and drive costs through the roof.
3. **Broken Dependency Contracts:** Migrated modules often fail to integrate because data access, foreign keys, and shared DTOs are not mapped statically before code generation.

This engine solves these challenges through a **Zero-Token Pre-Processing Layer**, **Spec-Driven Slicing**, and **Headless Autonomous Multi-CLI Orchestration** backed by Google Gemini Pro CLI (`agy`).

---

## 2. Core Operating Principles

The system operates on three foundational engineering principles:

```
┌───────────────────────────────────────────────────────────────────────────┐
│                           OPERATING PHILOSOPHY                            │
├─────────────────────────────┬──────────────────────────────┬──────────────┤
│  1. 0% Token Pre-Processing │ 2. One-Shot Context Packets │ 3. Quality   │
│     (Tree-sitter & SQLGlot) │    (Repomix XML + Spec Kit)  │    Gates     │
│                             │                              │    (Local)   │
│  • AST parsing              • 1 module per CLI block       • Cargo /      │
│  • Call graphs & dead code  • Zero prompt loops            • PHPStan /    │
│  • DDL & table lineage      • Complete business scope      • Pytest /     │
│  • 100% offline & free      • Headless zero-permission     • SQL checks   │
└─────────────────────────────┴──────────────────────────────┴──────────────┘
```

### Principle A: 0% Token Static Intelligence
Before any AI model is invoked, deterministic static analysis tools parse the codebase:
- **Tree-sitter** scans Abstract Syntax Trees (ASTs) across PHP, Python, JavaScript, and TypeScript, mapping every class, method, function call, and candidate for dead-code pruning.
- **SQLGlot** parses embedded SQL queries and migration schemas, tracing table lineages, joins, primary keys, and foreign-key constraints.
- **Consolidated Architecture Graph (`graph.json`)**: Merges code dependencies and database schemas into an unified NetworkX dependency graph.

### Principle B: One-Shot Context Isolation (Slicing)
Instead of monolithic ingestion, the codebase is isolated into feature domains:
- **Repomix Slicer** creates an XML context bundle (`slice_<module>.xml`) containing only the relevant source files and their schema definitions.
- **GitHub Spec Kit (SDD)** produces a technical specification (`spec_<module>.md`) outlining domain invariants, DTO contracts, and architectural expectations.
- A headless AI CLI process receives **1 Spec + 1 Slice XML**, allowing it to reason deeply about the module in a single execution step without continuous dialogue.

### Principle C: Local Quality Gates (Deterministic Verification)
Generated code is never accepted on trust:
- Syntactic validity, type contracts, and tests are executed locally by language toolchains (**`cargo check`**, **`cargo test`**, **`php -l`**, **`phpunit`**, **`pytest`**, and **`go test`**) before auto-committing to Git.

---

## 3. The 6-Stage Autonomous Pipeline

```mermaid
flowchart TD
    subgraph S0["Stage 0: Ingestion & Discovery"]
        R["Source Repository\n(e.g., salto-ai-api-develop, odoo)"] --> S["Directory & Framework Resolver"]
    end

    subgraph S1["Stage 1: Static Parsing (0% Token)"]
        S --> TS["Tree-sitter AST Scanner\n(Classes, Functions, Calls, Dead Code)"]
        S --> SG["SQLGlot Engine & Migration Parser\n(Tables, Columns, Foreign Keys)"]
        TS & SG --> G["graph.json\n(Unified Dependency Graph)"]
    end

    subgraph S2S3["Stage 2 & 3: Slicing & Spec-Driven Development"]
        G --> SL["Repomix Slicer\n(Generates slices/slice_*.xml)"]
        G --> SP["Spec Kit Engine\n(Generates specs/modules/spec_*.md)"]
    end

    subgraph S4["Stage 4: Headless Multi-CLI AI Fleet (Google Gemini Pro)"]
        SL & SP --> CLI1["CLI Block 01: project\n(agy headless session)"]
        SL & SP --> CLI2["CLI Block 02: aicopilot\n(agy headless session)"]
        SL & SP --> CLIN["CLI Block N: module_n\n(agy headless session)"]
        CLI1 & CLI2 & CLIN --> CODE["Generated Target Code\n(outputs/<project>_<stack>/)"]
    end

    subgraph S5["Stage 5: Local Quality Gates"]
        CODE --> QG1["Gate 1: Syntax & Compiler Linting"]
        CODE --> QG2["Gate 2: Concurrency & Schema Decoupling"]
        CODE --> QG3["Gate 3: Automated Unit & Integration Tests"]
    end

    subgraph S6["Stage 6: Finalization & Git Packaging"]
        QG3 --> GIT["Git Auto-Commit & Workspace Packaging\n(Cargo.toml / composer.json / run.sh)"]
    end
```

| Stage | Name | Description | Token Cost |
| :--- | :--- | :--- | :--- |
| **Stage 0** | **Repository Ingestion** | Resolves local repos, monorepo structures (`addons/`, `src/app/Modules/`, `specs/`). | **0%** |
| **Stage 1** | **Tree-sitter & SQLGlot** | Extracts functions, classes, calls, dead code, tables, and migration schemas. | **0%** |
| **Stage 2** | **Repomix Slicer** | Slices the repository into isolated, single-module XML context packages. | **0%** |
| **Stage 3** | **Spec Kit (SDD)** | Generates System Constitution and module-level technical specifications (`spec_*.md`). | **0%** |
| **Stage 4** | **Multi-CLI AI Fleet** | Spawns headless Gemini Pro CLI instances (`agy`) with `--dangerously-skip-permissions`. Streams deep architectural reasoning and generates Clean Architecture source code. | **Optimized One-Shot** |
| **Stage 5** | **Quality Gates** | Verifies generated code using compiler checks, AST validators, and test suites. | **0%** |
| **Stage 6** | **Production Finalizer** | Generates workspace root files (`Cargo.toml`, `run.sh`), performs auto-commits to Git. | **0%** |

---

## 4. Multi-Stack Target Architecture

The engine transforms source modules into standard production-ready stacks:

### 🦀 Rust (Axum + Tokio + Serde)
- **Runtime:** Tokio asynchronous event loop with zero-cost abstractions.
- **Routing & Web:** Axum 0.7 with type-safe extractors (`State`, `Json`, `Path`).
- **Data Access:** SQLx compile-time checked queries or Repository Trait with In-Memory Mocking for ultra-fast CI/CD unit testing without a live database.
- **Artifacts:** `Cargo.toml`, `src/models.rs`, `src/repository.rs`, `src/services.rs`, `src/handlers.rs`, `src/lib.rs`, `tests/test_<mod>.rs`.

### 🐘 Laravel 11 REST API (PHP 8.3)
- **Domain Layer:** Eloquent Models with UUID primary keys and casted attributes.
- **Service Layer:** Decoupled Business Services injected into Controllers.
- **Transport:** Standardized JSON Resource responses with PSR-12 conformance.
- **Testing:** Automated Feature Tests (`TestCase::assertStatus(200/201)`).

### ⚛️ TypeScript / Node / React Native
- **Architecture:** Clean Architecture with dependency inversion.
- **Type Contracts:** Strict TypeScript interfaces without `any`.
- **Testing:** Jest Unit & Integration Test Suites.

### 🐹 Golang (Gin + GORM)
- **Architecture:** Standard Go Project Layout (Entity -> Repository -> Service -> Handler).
- **Concurrency:** Goroutines with safe channel communication.

---

## 5. Engine Component Breakdown

```
engine/
├── core/
│   ├── tree_sitter_scanner.py    # Polyglot AST analysis (Python, PHP, JS, TS)
│   ├── sqlglot_scanner.py        # SQLGlot dialect transpilation & schema parsing
│   ├── graph_builder.py          # NetworkX architecture dependency graph builder
│   ├── repomix_slicer.py         # Sub-context XML packaging engine
│   ├── speckit_generator.py      # Spec-Driven Development spec generator
│   └── hook_runner.py            # Local verification hooks (AST, SQLGlot, Pytest)
└── pipeline_runner.py            # Asynchronous 6-Stage Multi-CLI Orchestrator
```

- **`TreeSitterScanner`**: Parses source code files using native tree-sitter grammars and regex fallback extractors, discovering classes, methods, call hierarchies, and dead code indicators.
- **`SQLGlotScanner`**: Extracts table schemas and parses embedded DDL queries, identifying read/write dependencies and relationship foreign keys.
- **`GraphBuilder`**: Merges AST nodes and database entities into a cohesive graph, resolving domain modules across Odoo, Laravel DDD, and monorepos.
- **`AsyncPipelineRunner`**: Controls headless CLI execution, handles real-time Server-Sent Events (SSE) broadcasting, and supports **Incremental Updates** (targeting a single module without regenerating untouched modules).

---

## 6. Real-Time Web Dashboard & SSE Streaming

The web interface (`web/server.py` and `web/static/index.html`) provides an interactive command center:

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  AUTONOMOUS MULTI-CLI PIPELINE DASHBOARD                                     │
├──────────────────────────────────────────────────────────────────────────────┤
│  [Source Repo] repos/salto-ai-api-develop  ▼  [Stack] Rust (Axum)  ▼        │
│  [Target Module] (Empty = ALL 15 MODULES)   [🚀 Kích Hoạt Multi-CLI]        │
├──────────────────────────────────────────────────────────────────────────────┤
│  STAGE PIPELINE (SVG Interactive Flow):                                      │
│  [Stage 0: Repo] ──> [Stage 1: AST] ──> [Stage 2: Slice] ──> [Stage 3: Spec]│
│                                                                   │          │
│  [Stage 6: Build] <── [Stage 5: Quality] <── [Stage 4: Multi-CLI Fleet]     │
│                                              ┌──────┐ ┌──────┐ ┌──────┐      │
│                                              │CLI-01│ │CLI-02│ │CLI-03│ ...  │
│                                              └──────┘ └──────┘ └──────┘      │
├──────────────────────────────────────────────────────────────────────────────┤
│  LIVE TERMINAL SCREEN (Real-time SSE Stream):                                │
│  [CLI-01 reasoning] pub struct Project { id: Uuid, name: String, ... }      │
│  [CLI-01 reasoning] impl ProjectRepository for PgProjectRepository ...      │
│  ✔ [CLI-01] Complete (354 reasoning lines, 6 files generated)                │
└──────────────────────────────────────────────────────────────────────────────┘
```

- **Live SSE Event Stream (`/api/pipeline/stream`)**: Pushes line-by-line model reasoning directly from the Gemini CLI into the browser.
- **Interactive CLI Inspector**: Click any CLI square block to inspect its generated files, execution command, context payload stats, and architectural markdown.
- **Native macOS Picker (`/api/repos/browse-mac`)**: Select local repository directories via native Finder dialogs.
- **Database Schema Inspector (`/api/database/schema`)**: Visualizes all parsed DDL migration tables and columns.

---

## 7. Installation & Quickstart

### Prerequisites
- Python 3.11+
- [uv](https://github.com/astral-sh/uv) (recommended) or `pip`
- Google Antigravity / Gemini CLI binary (`agy`) installed at `~/.local/bin/agy` or available on system `$PATH`.

### Setup
```bash
# 1. Clone workspace and navigate into directory
cd /path/to/workspace

# 2. Create virtual environment and install dependencies
uv venv .venv --python 3.11
source .venv/bin/activate
uv pip install -r requirements.txt

# 3. Start the Web Dashboard
python web/server.py
```
Access the dashboard at `http://localhost:8080`.

### Running via API / CLI
```bash
# Run full pipeline for Salto AI targeting Rust (all modules)
curl -X POST http://localhost:8080/api/pipeline/start \
  -H "Content-Type: application/json" \
  -d '{
    "repo_source": "repos/salto-ai-api-develop",
    "target_stack": "rust",
    "force_live_cli": true
  }'

# Run incremental update for a single module (e.g. project)
curl -X POST http://localhost:8080/api/pipeline/start \
  -H "Content-Type: application/json" \
  -d '{
    "repo_source": "repos/salto-ai-api-develop",
    "target_stack": "rust",
    "target_module": "project",
    "force_live_cli": true
  }'
```

---

## 8. Repository Directory Structure

```
├── engine/                       # Core orchestration and static analysis engine
│   ├── core/                     # AST, SQLGlot, Graph, Slicer, SpecKit modules
│   └── pipeline_runner.py        # Asynchronous multi-CLI pipeline orchestrator
├── web/                          # Web server and dashboard UI
│   ├── server.py                 # Starlette + SSE API server
│   └── static/
│       └── index.html            # Single-Page Application (Tailwind + SVG Flow)
├── repos/                        # Ingested source repositories (e.g., salto-ai-api-develop)
├── specs/                        # Spec Kit outputs (specs, slices, graphs, cli cache)
├── outputs/                      # Modernized target codebases (e.g., salto-ai-api-develop_rust)
├── tests/                        # Pipeline unit and integration tests
├── requirements.txt              # Python runtime dependencies
└── README.md                     # System documentation (English & Vietnamese)
```

---

# 🇻🇳 Tài Liệu Tiếng Việt

## 1. Tổng Quan Hệ Thống

**Autonomous Multi-CLI Migration Engine** là nền tảng tự động hóa di chuyển và tái cấu trúc mã nguồn thông minh, được thiết kế chuyên biệt để chuyển đổi các kho mã nguồn monolithic phức tạp (như Odoo ERP, hệ thống modular DDD Laravel, ứng dụng PHP/Python cũ) sang các kiến trúc hiện đại chuẩn hóa: **Rust (Axum + Tokio)**, **Laravel 11 REST API**, **Golang (Gin + GORM)** và **TypeScript Clean Architecture**.

Khi áp dụng LLM vào các dự án phần mềm quy mô lớn, các kỹ sư thường gặp 3 vấn đề nghiêm trọng:
1. **Tràn ngữ cảnh (Context Window Overflow) & Ảo giác (Hallucination):** Đưa toàn bộ 10.000 – 50.000 tệp vào prompt khiến mô hình bị quá tải và sinh mã sai lệch.
2. **Tiêu tốn Quota / Token:** Lặp lại các cuộc hội thoại trao đổi làm cạn kiệt tài khoản và chi phí tăng vọt.
3. **Mất liên kết phụ thuộc (Broken Contracts):** Code sinh ra không khớp quan hệ cơ sở dữ liệu, khoá ngoại và các DTO giữa các module.

Hệ thống giải quyết triệt để các bài toán trên bằng cách kết hợp **Tầng phân tích tĩnh 0% Token**, **Cơ chế cắt lát ngữ cảnh Repomix Slicer**, và **Đội ngũ CLI AI độc lập (Multi-CLI Fleet)** vận hành không cần tương tác thủ công (`--dangerously-skip-permissions`).

---

## 2. Nguyên Lý Hoạt Động Cốt Lõi

Hệ thống vận hành dựa trên 3 nguyên lý kỹ thuật bất biến:

### Nguyên lý 1: Trí Tuệ Tĩnh 0% Token (Zero-Token Static Intelligence)
Trước khi bất kỳ mô hình AI nào được kích hoạt, các công cụ phân tích tĩnh chạy trực tiếp trên máy cục bộ với chi phí 0 token:
- **Tree-sitter AST Scanner:** Quét cây cú pháp trừu tượng đa ngôn ngữ (PHP, Python, JS, TS) để bóc tách toàn bộ hàm, lớp, đồ thị gọi hàm (`calls`) và nhận diện các đoạn mã chết (`dead-code candidates`).
- **SQLGlot Scanner:** Chuẩn hóa toàn bộ câu lệnh truy vấn SQL nhúng và đọc các migration DDL, xác định rõ bảng đọc, bảng ghi, mệnh đề JOIN, khóa chính và khóa ngoại.
- **Bản đồ kiến trúc thống nhất (`graph.json`):** Hợp nhất toàn bộ liên kết giữa Code và Cơ sở dữ liệu thành đồ thị phụ thuộc NetworkX.

### Nguyên lý 2: Đóng Gói Ngữ Cảnh Độc Lập One-Shot (One-Shot Context Isolation)
Thay vì nạp toàn bộ repo vào AI, hệ thống chia nhỏ thành từng miền tính năng (Domain Slicing):
- **Repomix Slicer:** Tạo gói ngữ cảnh XML khép kín (`slice_<module>.xml`) chỉ chứa đúng mã nguồn và cấu trúc bảng của module đó.
- **GitHub Spec Kit (SDD):** Sinh tài liệu đặc tả kiến trúc (`spec_<module>.md`) gồm các bất biến nghiệp vụ, quy tắc dữ liệu và hướng dẫn Clean Architecture.
- Mỗi tiến trình CLI nhận duy nhất **1 Spec + 1 Slice XML**, cho phép suy luận kiến trúc và sinh mã hoàn chỉnh chỉ trong 1 lần thực thi duy nhất.

### Nguyên lý 3: Cổng Nghiệm Thu Chất Lượng Cục Bộ (Local Quality Gates)
Mã nguồn sinh ra không được chấp nhận bằng mắt thường mà phải vượt qua cổng kiểm tra nghiêm ngặt:
- Trình biên dịch và bộ kiểm thử nội bộ (**`cargo check`**, **`cargo test`**, **`php -l`**, **`phpunit`**, **`pytest`**, **`go test`**) chạy trực tiếp trên máy để đảm bảo mã nguồn tuân thủ 100% cú pháp và logic trước khi tự động Git commit.

---

## 3. Quy Trình 6 Giai Đoạn Tự Động

```
[Kho Nguồn: repos/]
       │
       ▼
[Giai đoạn 0: Tiếp nhận & Nhận diện Monorepo]
       │
       ▼
[Giai đoạn 1: Quét Tree-sitter AST & SQLGlot (0% Token)] ➔ graph.json
       │
       ▼
[Giai đoạn 2: Cắt lát Repomix Slicer] ➔ slices/slice_*.xml
       │
       ▼
[Giai đoạn 3: GitHub Spec Kit (SDD)] ➔ specs/modules/spec_*.md
       │
       ▼
[Giai đoạn 4: Đội ngũ Multi-CLI AI (Gemini Pro agy)] ➔ outputs/<project>_<stack>/
       │   ├── CLI-01: Module A (Suy luận kiến trúc + Viết Code)
       │   ├── CLI-02: Module B (Suy luận kiến trúc + Viết Code)
       │   └── CLI-N:  Module N (...)
       ▼
[Giai đoạn 5: Cổng kiểm thử chất lượng Local (Cargo/PHPUnit/Jest/Pytest)]
       │
       ▼
[Giai đoạn 6: Đóng gói sản phẩm & Auto Commit Git]
```

### Chi Tiết Từng Giai Đoạn

1. **Giai đoạn 0 (Stage 0 - Tiếp nhận):**
   - Đọc kho nguồn từ `repos/` hoặc mở thư mục trực tiếp từ Finder trên macOS. Tự động nhận diện cấu trúc Odoo (`addons/`), Laravel DDD (`src/app/Modules/`), hoặc monorepo.
2. **Giai đoạn 1 (Stage 1 - Quét tĩnh 0% Token):**
   - Tree-sitter và SQLGlot quét hàng ngàn tệp chỉ trong vài giây. Khám phá 100% các lớp, hàm, bảng migration CSDL (ví dụ: bóc tách 229 bảng CSDL của Salto AI).
3. **Giai đoạn 2 (Stage 2 - Cắt lát Repomix):**
   - Đóng gói từng cụm module thành các tệp `slices/slice_<mod>.xml`.
4. **Giai đoạn 3 (Stage 3 - Bản tả kỹ thuật SDD):**
   - Xây dựng Hiến pháp hệ thống (`constitution.md`) và các bản đặc tả kỹ thuật chi tiết (`spec_<mod>.md`).
5. **Giai đoạn 4 (Stage 4 - Đội ngũ Multi-CLI):**
   - Khởi chạy các khối CLI độc lập chạy song song hoặc tuần tự.
   - Trực tiếp stream dòng suy luận tư duy kiến trúc (Mental Model, DTOs, Repository Trait, Service Layer, Handlers).
   - **Hỗ trợ Cập Nhật Gia Tăng (Incremental Mode):** Nếu điền vào ô "Module Đích", hệ thống chỉ cập nhật duy nhất module đó và giữ nguyên 100% các phần còn lại.
6. **Giai đoạn 5 (Stage 5 - Nghiệm thu chất lượng):**
   - Chạy các cổng kiểm thử tương ứng với ngôn ngữ đích (Cargo tests cho Rust, PSR-12 & Feature tests cho Laravel, Jest cho TypeScript, Pytest cho Python).
7. **Giai đoạn 6 (Stage 6 - Đóng gói & Auto Commit):**
   - Tự động hoàn thiện cấu trúc workspace (`Cargo.toml` gốc, `run.sh`), thực hiện commit Git với thông điệp chuẩn hóa.

---

## 4. Ngăn Xếp Đích Đa Ngôn Ngữ

Hệ thống hỗ trợ chuyển đổi linh hoạt sang nhiều kiến trúc đích:

- **🦀 Rust (Axum + Tokio + Serde):**
  - Chuyển đổi toàn bộ logic sang kiến trúc bất đồng bộ hiệu năng cao.
  - Sử dụng Enum cho State Machine, Newtype/UUID cho tính an toàn bộ nhớ.
  - Tách biệt `Repository Trait` hỗ trợ Mocking In-Memory trong Unit Test mà không cần dựng Postgres container.
- **🐘 Laravel 11 REST API:**
  - Chuẩn hóa Eloquent Models, Form Request Validation, Service Layer và Feature Tests theo chuẩn PSR-12.
- **⚛️ TypeScript Clean Architecture:**
  - Định nghĩa Type Contracts chặt chẽ, tách rời Controller, Service và Repository, kèm bộ test Jest TDD.
- **🐹 Golang (Gin + GORM):**
  - Layout package chuẩn Go, tối ưu concurrency với Goroutines.
- **🐍 Python Clean Architecture (FastAPI / Pytest):**
  - Pydantic v2 schemas, Dependency Injection, chống SQL Injection với SQLGlot.

---

## 5. Phân Tích Các Module Thành Phần Trong Engine

- `engine/core/tree_sitter_scanner.py`: Trình phân tích cây cú pháp AST đa ngôn ngữ (hỗ trợ PHP, Python, JS, TS).
- `engine/core/sqlglot_scanner.py`: Trình dịch và bóc tách DDL, phân tích Data Lineage và chống SQL Injection.
- `engine/core/graph_builder.py`: Bộ xây dựng đồ thị phụ thuộc toàn diện kết nối giữa mã nguồn và thực thể cơ sở dữ liệu.
- `engine/core/repomix_slicer.py`: Bộ chia nhỏ ngữ cảnh thành các gói XML độc lập.
- `engine/core/speckit_generator.py`: Bộ sinh đặc tả kỹ thuật theo chuẩn GitHub Spec-Driven Development.
- `engine/core/hook_runner.py`: Bộ điều phối các bài test kiểm tra cú pháp và logic cục bộ.
- `engine/pipeline_runner.py`: Trình điều phối luồng 6 giai đoạn, điều khiển tiến trình `agy` CLI và truyền phát sự kiện SSE thời gian thực.

---

## 6. Giao Diện Web Dashboard Thời Gian Thực

Giao diện web hiện đại được tích hợp sẵn tại `web/` giúp người dùng dễ dàng theo dõi và điều khiển:
- **Đồ thị SVG tương tác:** Hiển thị trực quan quy trình 6 giai đoạn và các khối CLI đang hoạt động theo thời gian thực.
- **Màn hình Terminal Live SSE:** Truyền phát từng dòng tư duy suy luận của Gemini CLI mà không bị gián đoạn.
- **Bộ kiểm tra CLI Inspector:** Cho phép bấm vào từng khối CLI để xem ngay mã nguồn đã sinh, câu lệnh thực thi và độ dài ngữ cảnh.
- **Chọn thư mục trực tiếp từ macOS Finder:** Tích hợp gọi hộp thoại native của macOS để nạp repo nhanh chóng.
- **Cơ chế xoá an toàn:** Hỗ trợ xoá output hoặc làm sạch dữ liệu để kiểm thử lại từ đầu chỉ bằng một cú nhấp chuột.

---

## 7. Hướng Dẫn Cài Đặt & Sử Dụng

### Yêu Cầu Môi Trường
- Python 3.11 trở lên.
- Quản lý gói `uv` (khuyên dùng) hoặc `pip`.
- Binary Google Antigravity / Gemini CLI (`agy`) đã được cài đặt và cấu hình sẵn trên máy.

### Khởi Chạy
```bash
# 1. Kích hoạt môi trường ảo
source .venv/bin/activate

# 2. Khởi động Web Server
python web/server.py
```
Truy cập giao diện tại: **`http://localhost:8080`**.

### Cách Chạy Kiểm Thử Toàn Bộ Hoặc Gia Tăng

1. **Chạy Toàn Bộ Tất Cả Các Module (Toàn Diện):**
   - Chọn Kho Nguồn: `repos/salto-ai-api-develop`
   - Chọn Ngăn Xếp: `Rust` (hoặc `Laravel 11`)
   - Ô **"Module Đích"**: **Để trống hoàn toàn**
   - Bấm **"🚀 Kích Hoạt Multi-CLI"**.

2. **Chạy Riêng 1 Module (Cập Nhật Gia Tăng):**
   - Nhập tên module vào ô **"Module Đích"** (ví dụ: `project`).
   - Bấm **"🚀 Kích Hoạt Multi-CLI"**. Hệ thống sẽ chỉ cập nhật module này và giữ nguyên các phần khác.

---

## 8. Cấu Trúc Thư Mục Dự Án

```
├── engine/                       # Nhân điều phối và phân tích tĩnh (Core Engine)
│   ├── core/                     # Các module quét AST, SQLGlot, Graph, Slicer, Spec Kit
│   └── pipeline_runner.py        # Bộ điều phối Pipeline bất đồng bộ 6 giai đoạn
├── web/                          # Máy chủ Web và giao diện điều khiển
│   ├── server.py                 # Starlette API Server & SSE Streaming
│   └── static/
│       └── index.html            # Ứng dụng SPA (Tailwind CSS + SVG Dynamic Flow)
├── repos/                        # Thư mục chứa các repo nguồn (salto-ai-api-develop, odoo, ...)
├── specs/                        # Dữ liệu Spec Kit (specs, slices, graphs, cli cache)
├── outputs/                      # Mã nguồn đã chuyển đổi hoàn chỉnh (salto-ai-api-develop_rust, ...)
├── tests/                        # Bộ kiểm thử tự động của chính hệ thống
├── requirements.txt              # Danh sách thư viện Python phụ thuộc
└── README.md                     # Bản tài liệu hướng dẫn (Song ngữ Anh - Việt)
```

---
*Developed with Google DeepMind Antigravity Multi-CLI Architecture.*
