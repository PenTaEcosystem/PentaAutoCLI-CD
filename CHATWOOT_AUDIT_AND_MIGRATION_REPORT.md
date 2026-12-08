# Báo cáo Kiểm toán Hệ thống & Chạy thử Chuyển đổi Mã nguồn Chatwoot (`penta-autocli-v2`)

- **Ngày hoàn tất:** 2026-11-22
- **Hệ thống được kiểm toán:** `penta-autocli-v2` (*Human-in-the-Loop Spec-Driven Module Modernization Workbench*)
- **Repository thử nghiệm:** `repos/chatwoot` (Rails + Vue 3 / JS / TS, 10.091 tệp nguồn) → mục tiêu `typescript` (`specs/chatwoot/output/chatwoot_ts/`)
- **Kỹ sư đọc spec, ra quyết định và ký duyệt:** `engineer-antigravity`

---

## 1. Các điểm chưa hợp lý phát hiện trong hệ thống & đã khắc phục

### 1.1. Phân tích tĩnh (Stage 1) & tách Bounded Context
| # | Điểm chưa hợp lý trước khi sửa | Tác động trên `repos/chatwoot` | Cách khắc phục (file đã sửa) |
|---|---|---|---|
| 1 | `reference_edges()` đối chiếu tên file (stem) xuyên ngôn ngữ (Ruby ↔ JS/Vue) và không lọc các stem chung chung (`index`, `config`, `data`, `utils`). | Tạo **1.209 cạnh phụ thuộc giả** giữa Rails và Vue/JS, dính cả repo thành 1 cụm phụ thuộc vòng (SCC) khổng lồ **145 module**. | Thêm `lang_family()` + bộ lọc `_GENERIC_STEMS` trong `engine/core/module_splitter.py` và khoanh vùng hàm/import theo `lang_family` trong `engine/core/graph_builder.py` → giảm từ **1.209 → 0** cạnh xuyên ngôn ngữ; tách đúng 2 SCC thuần runtime (`62` JS/Vue + `68` Ruby) và giải phóng **57 module DAG-sạch**. |
| 2 | Không đọc lược đồ Rails `db/schema.rb` và ánh xạ bảng ActiveRecord. | Báo cáo **0 bảng** dù Chatwoot là ứng dụng Rails có schema PostgreSQL lớn. | Bổ sung `_parse_rails_schema()` trong `engine/core/graph_builder.py` → nhận diện **112 bảng PostgreSQL thực** kèm cột và khóa ngoại. |
| 3 | Bộ lọc file phi-nghiệp-vụ chưa loại `specs/`, `*.story.*`, `vitest.*`, `vite.*`, `tailwind.*`, `rubocop`, `docker`, `.github`, `.circleci`, `swagger`, `docs`. | Lẫn file test, Storybook, cấu hình build/CI vào danh sách module migration. | Mở rộng `NON_MIGRATION_DIRS`, thêm `_STORY_FILE` và `_TOOLING_CONFIG_FILE` trong `engine/core/module_splitter.py`, giữ nguyên virtual `markdown_spec` trong `graph_builder.py`, sửa lỗi lặp tiền tố tên module (`config_config_core` → `config_core`). |
| 4 | Scanner bỏ sót `.mjs/.cjs/.mts` và quét cả `<template>/<style>` trong `.vue`. | Sinh hàm giả từ thẻ HTML/CSS trong file `.vue`. | Bổ sung đuôi file vào `SCANNED_SUFFIXES` và chỉ quét block `<script>...</script>` (giữ đúng số dòng) trong `engine/core/tree_sitter_scanner.py`. |

### 1.2. Pre-CI/CD Gate, Vòng tự sửa lỗi (Self-Healing) & Điều phối Multi-CLI
| # | Điểm chưa hợp lý trước khi sửa | Tác động thực tế | Cách khắc phục (file đã sửa) |
|---|---|---|---|
| 5 | `typescript` (`tsc`) và `@types/node` chưa được cài trong `package.json`; Gate 2 TypeScript chỉ chạy `tsc`, không chạy unit test. | Phiên chạy cũ `app_javascript_shared_markdown` thất bại 4/4 lượt vì `SKIPPED_TOOL_MISSING` ở Gate 2 và agent chạy `npm install` làm bẩn worktree. | Cài `typescript@^5.9.3`, `@types/node`, `markdown-it@^14.3.3`, `markdown-it-link-attributes@^4.0.1`, `@types/markdown-it`, `@types/markdown-it-link-attributes` trong `package.json`; nâng cấp `_run_typescript_checks()` trong `engine/hooks/pre_ci_gate.py` chạy cả `tsc --noEmit` lẫn `node --experimental-strip-types --no-warnings --test`. |
| 6 | `_build_diagnostics_prompt()` bỏ qua trạng thái `GateStatus.SKIPPED_TOOL_MISSING` dù `strict_tools=True`. | Khi Gate 2 FAIL vì thiếu tool, prompt phản hồi gửi cho AI bị **rỗng** (`""`). | Đưa `SKIPPED_TOOL_MISSING` (khi `strict_tools=True`) vào `_build_diagnostics_prompt()` trong `engine/hooks/pre_ci_gate.py`. |
| 7 | `module_builder.py` chạy Gate với `auto_fix=False` trong vòng tự sửa; prompt cấm toàn bộ gói npm ("Node built-ins only") khiến AI tạo stub `RENDERER_BLOCKED` thay vì dùng `markdown-it`. | Lãng phí 2–3 lượt tự sửa chỉ vì format Biome; hoặc tạo stub không chạy được cho module dùng thư viện chuẩn (`markdown-it`). | Bật `auto_fix=True` khi chạy Gate trong `engine/pipeline/module_builder.py` (re-stage sau khi Biome auto-fix), cập nhật `gates/biome.production.json` bỏ qua `package-lock.json`, cập nhật `module_builder.py` & `engine/hooks/acceptance.py` cho phép import các gói đã cài sẵn trong workbench (khai báo trong `{module}/package.json` `dependencies`, không chạy `npm install`, không stub), dùng `process.stdout.write` thay `console.log`. |
| 8 | `claude` CLI trong `pipeline_runner.py` không có `--strict-mcp-config --tools Read,Write,Edit,Glob,Grep`. | `claude.exe` tự khởi chạy `engine/mcp_server.py` gây **treo >6 phút (0 file được ghi)** và phá vỡ cô lập spec read-only. | Thêm `--strict-mcp-config --tools Read,Write,Edit,Glob,Grep` cho agent và `--strict-mcp-config` cho rule extractor trong `engine/pipeline_runner.py`. |
| 9 | Layout TypeScript đặt `tsconfig.json` ở root output repo; nhãn stack ghi nhầm `"React Native"`; `is_merged()` không ưu tiên `cli_sessions_<stack>`; Stage 5 integration chỉ kiểm tra mỗi `--module` hiện tại. | Xung đột file khi merge nhiều module; không phát hiện hồi quy chéo giữa các module đã merge trên `main`. | Chuyển sang `{module}/tsconfig.json` + `{module}/package.json` riêng biệt, sửa nhãn thành `"TypeScript (Node / Clean Architecture)"`, sửa `is_merged()`, `_dependency_note()`, và chạy Stage 5 integration cho **toàn bộ module đã merge** trên `main` (`engine/pipeline_runner.py`). |
| 10 | Ghi file spec không atomic → sự cố tắt đột ngột trước đó (2026-11-20) làm 39 file trong `specs/chatwoot/{modules,slices}` biến thành byte `\x00`; `load_spec` crash; `rule_extractor.verify_source` không hiểu trích dẫn nhiều file nối bằng `;`; `board.py` & `cli.py inspect` không nạp `contracts.json`; `cli.py run` mặc định rebuild lại cả module đã `MERGED`. | Mất spec khi crash; board hiển thị sai sau khi cắt vòng bằng contract; tốn token build lại module đã xong. | Dùng ghi atomic (`flush` + `os.fsync` + `os.replace`) và tự cách ly file hỏng sang `*.corrupt` trong `engine/spec_generator/spec_store.py`; hỗ trợ trích dẫn đa file trong `rule_extractor.py`; nạp `contracts.json` trong `board.py` và `cli.py`; mặc định tái sử dụng module `MERGED` (thêm `--force-rebuild`) trong `cli.py` và đồng bộ `web/server.py`. |

---

## 2. Sổ ký duyệt Spec & Quyết định Kỹ sư (`engineer-antigravity`)

Toàn bộ 39 tệp spec/slice bị hỏng byte `\x00` từ đợt crash cũ đã được dọn sạch; trích xuất lại spec mới (0 trích dẫn chưa xác minh), đối chiếu trực tiếp mã nguồn legacy và các bộ test Vitest gốc của Chatwoot (`ValidatorsHelper.spec.js`, `cache.spec.js`, `localStorage.spec.js`, `MessageFormatter.spec.js`, `mitt.js`, `Snackbar.vue`, `SnackbarContainer.vue`), trả lời **41/41 câu hỏi mở** và ký duyệt đầy đủ bằng `cli.py approve --by engineer-antigravity`:

| Module | Luật (Rules) | Câu hỏi đã chốt | Ca Acceptance | Hash duyệt (`brief_sha256`) | Thời điểm ký (UTC) | Quyết định kỹ sư trọng yếu |
|---|---:|---:|---:|---|---|---|
| `app_javascript_shared_validator` | 12 | 10 / 10 | 28 | `efbea772e194` | `2026-11-22T11:04:01Z` | Ném `TypeError` rõ ràng cho input null/undefined; giữ chuẩn E.164 (`+` + 1–14 số), regex IPv4/domain/slug đúng theo `ValidatorsHelper.spec.js`; sửa nhận diện flag regex an toàn. |
| `app_javascript_shared_cache` | 9 | 9 / 9 | 5 | `02832fd81506` | `2026-11-22T11:04:02Z` | Giữ ranh giới hết hạn nghiêm ngặt `>`; `expiry = null/undefined` về 24h; chuẩn hóa record hỏng về `null`; giữ khóa phụ `:ts`; hỗ trợ `Storage` injectable + fallback Map trong Node; sửa bug `getFlag` ở `localStorage.js:37`; không dùng `console.error`. |
| `app_javascript_shared_mitt` | 1 | 4 / 4 | 3 | `b657a2a0c672` | `2026-11-22T11:04:03Z` | Tự triển khai `mitt` v3 zero-dependency bằng TypeScript (hỗ trợ wildcard `*`, `on/off/emit/all`), export singleton `emitter` + `createEmitter`/`create_emitter` + helper `emit_event`, `listener_count`, `clear_listeners`. |
| `app_javascript_dashboard_snackbar` | 10 | 8 / 8 | 4 | `e6ba82cf7193` | `2026-11-22T11:04:04Z` | Phụ thuộc trực tiếp vào `emitter` từ `../app_javascript_shared_mitt/controller.ts`; giữ hành vi FIFO `shift()` + dọn timer bằng `dispose()` và `timer.unref()`; key đơn điệu tăng tránh trùng trong cùng 1 ms; injectable `i18n` và `popover`. |
| `app_javascript_shared_markdown` | 18 | 10 / 10 | 15 | `1d29d22a90a2` | `2026-11-22T11:04:05Z` | Dùng `markdown-it` (`^14.3.2`) + `markdown-it-link-attributes` (`^4.0.1`) thật (loại bỏ hoàn toàn stub); bắt `TypeError` với URL ảnh tương đối; chặn CSS injection ở `cw_image_width`/`cw_image_height` nhưng giữ giá trị `auto` khớp `MessageFormatter.spec.js`; trích `plainText` không cần `DOMParser`. |
| **Tổng cộng** | **50** | **41 / 41 (0 mở)** | **55** | — | — | **5/5 APPROVED (`engineer-antigravity`)** |

---

## 3. Kết quả chạy thử Pipeline tự sửa lỗi & Chuyển đổi mã nguồn Chatwoot

Kho mã nguồn TypeScript đích: `specs/chatwoot/output/chatwoot_ts/` (nhánh `main`, commit cuối `f02ed64`, **36 tệp** gồm `.gitignore` + 5 module × 7 tệp, không có worktree tồn đọng).

| Module | Lượt chạy & Tự sửa lỗi | Gate 0–2 | Spec Acceptance | Trạng thái & Merge Commit |
|---|---|---|---|---|
| `app_javascript_shared_validator` | Attempt 1/4 PASS (đồng bộ lại hash spec mới 1/4 PASS) | PASS | **28 / 28** | `MERGED` (`bf1fe38`) |
| `app_javascript_shared_cache` | Đợt đầu phát hiện lỗi thứ tự ví dụ `R5#1` chạy trước `R7#1` → sửa thứ tự causal trong spec → Attempt 1/4 PASS | PASS | **5 / 5** | `MERGED` (`b4e3441`) |
| `app_javascript_shared_mitt` | Attempt 1/4 PASS | PASS | **3 / 3** | `MERGED` (`ba06a34`) |
| `app_javascript_dashboard_snackbar` | Attempt 1 FAIL Gate 2 (lỗi import liên module từ `mitt/controller.ts` thay vì `mitt/service.ts`) → **AI tự sửa ở Attempt 2/4 PASS** | PASS | **4 / 4** | `MERGED` (`0d691d7`) |
| `app_javascript_shared_markdown` | Đợt đầu dùng stub vì bị rule "Node built-ins only" chặn → cập nhật toolchain `markdown-it` + 15 ca test thực → Attempt 1 FAIL `tsc` (kiểu plugin `markdown-it-link-attributes`) → **AI tự sửa ở Attempt 2/4 PASS** | PASS | **15 / 15** | `MERGED` (`f02ed64`) |

---

## 4. Bằng chứng kiểm chứng cuối cùng (End-to-End Verification)

1. **Pre-CI/CD Production AI Gate (`python engine/hooks/pre_ci_gate.py specs/chatwoot/output/chatwoot_ts --stack typescript`):**
   - **Kết quả chung:** `PASS` (exit code `0`)
   - **Gate 0 (Secrets & Policy):** `PASS` — 36 file(s) (`builtin-secret-scanner`, 60 ms)
   - **Gate 1 (Biome v2 + GritQL):** `PASS` — 35 file(s) (1720 ms)
   - **Gate 2 (TypeScript Toolchain & Unit Tests):** `PASS` — `tsc --noEmit` PASS trên cả 5 `tsconfig.json` + `node --test` PASS trên cả 5 file test (7188 ms)
   - **Gate 3 (REA Parity):** `SKIPPED_NO_FILES` (REA CLI sẵn sàng)
2. **Chạy trực tiếp Unit Tests TypeScript (`node --experimental-strip-types --no-warnings --test specs/chatwoot/output/chatwoot_ts/*/*.test.ts`):**
   - **202 / 202 tests PASS** (53 suites, 0 fail, 0 skipped, 971 ms)
3. **Stage 5 Cross-Module Integration trên nhánh `main`:**
   - `app_javascript_dashboard_snackbar`: **4 passed, 0 failed**
   - `app_javascript_shared_cache`: **5 passed, 0 failed**
   - `app_javascript_shared_markdown`: **15 passed, 0 failed**
   - `app_javascript_shared_mitt`: **3 passed, 0 failed**
   - `app_javascript_shared_validator`: **28 passed, 0 failed**
   - **Tổng cộng: 55 / 55 acceptance cases PASS (0 failed).**
4. **Trạng thái Kanban Board (`build_board(Path("specs/chatwoot"))`):**
   - Tổng 187 module, 2 cụm SCC thuần ngôn ngữ, **5/5 module đã chuyển đổi nằm ở cột `done`** (`MERGED`, hash mới khớp, 0 câu hỏi mở).
5. **Kiểm định mã nguồn workbench `penta-autocli-v2`:**
   - `ruff check` trên 16 file Python đã sửa/thêm test: **All checks passed (0 errors)**.
   - Toàn bộ bộ test hồi quy `python -m pytest engine/tests --basetemp .pytest_tmp_final -q`: **72 passed, 0 failed** (gồm 3 bài test hồi quy mới bổ sung cho `pre_ci_gate`, `phase_a` Rails/polyglot, `spec_store` quarantine/citation, và `phase_b` contract cycle-cut).

---

## 5. Nâng cấp theo Triết lý `@poteto` (`pstack`) — 3 Phần & Thực nghiệm Chatwoot (2026-11-24)

### 5.1. Cấu hình Model mới (`pstack-models`)
- **CLI chính (`claude`):** đổi mặc định từ `haiku` → **`opus`** (`claude-opus-5-5`) với **`--effort high`** cho Stage 3 trích spec & Attempt 1, **tự nâng lên `--effort xhigh`** ở Attempt 2+ khi gặp lỗi Gate/Acceptance (`_retry_agents_for()` suy diễn động từ `self.agents`).
- **CLI dự phòng (`agy`):** đổi mặc định từ `gemini-4-hydrogen-high` → **`gemini-4-hydrogen-xhigh`**.
- **Môi trường:** native Windows (PowerShell + Python + Node v22 + `tsc` + Biome v2).

### 5.2. Danh sách file đã sửa / tạo mới theo 3 Phần
- **Phần 1 (*Durable Constraints*, Chặn rác `.md`, Chặn Stub & Phân tầng Model):**
  - Sửa `engine/hooks/pre_ci_gate.py`: thêm `scan_unsolicited_markdown` (`policy/unsolicited-markdown`) & `scan_unimplemented_stubs` (`policy/unimplemented-stub`, `policy/unavailable-stub-constant`) trong Gate 0 cho repo đích.
  - Sửa `engine/spec_generator/spec_store.py`: thêm `render_agent_brief_json()` xuất brief JSON tinh gọn (giữ `spec_<mod>.md` riêng cho con người đọc/duyệt).
  - Sửa `engine/pipeline/module_builder.py`: nạp `brief_<mod>.json` vào `.readonly-context-<mod>/`, hỗ trợ `retry_agents` nâng bậc từ Attempt 2+, thêm luật cấm `.md` rác & sửa tận gốc (*root-cause*), ghi nhận `brief_stats` và `model_tier`.
  - Sửa `engine/pipeline_runner.py`: cập nhật cấu hình `opus/high → xhigh` + `gemini-4-hydrogen-xhigh`, sửa dòng log `cmd_str` hiển thị đúng CLI đang chạy thật, thêm `_retry_agents_for()`.
  - Sửa `package.json`: cài sẵn `color2k@^2.0.2` phục vụ `app_javascript_shared_color`.
  - Sửa test: `engine/tests/test_pre_ci_gate.py`, `engine/tests/test_module_builder.py`.
  - **Module Chatwoot tạo mới:** `specs/chatwoot/output/chatwoot_ts/app_javascript_shared_color/` (7 tệp, `MERGED` `1f429fb`, Attempt 1/4 PASS, **20/20 acceptance**).
- **Phần 2 (*Verify First*: Tự động ghép Test gốc Legacy làm Golden Acceptance):**
  - Sửa `engine/spec_generator/rule_extractor.py`: thêm `find_legacy_test_files()` tự dò `specs/*.spec.{js,ts}`, `*_spec.rb`, `test_*.py`, `*_test.go`, `*Test.php` và đính kèm làm ngữ cảnh Golden Acceptance; giữ trích dẫn `source` chỉ trỏ về mã nguồn.
  - Sửa `engine/spec_generator/spec_store.py` & `cli.py`: thêm `uncovered_interfaces()` cảnh báo ngay khi `approve` nếu có hàm interface nào chưa có ca acceptance.
  - Sửa `engine/pipeline_runner.py`: lưu `legacy_tests` vào spec JSON và in thông báo ghép test gốc ở Stage 3.
  - Sửa test: `engine/tests/test_spec_review.py`.
  - **2 module Chatwoot tạo mới:**
    - `specs/chatwoot/output/chatwoot_ts/app_javascript_shared_keyboard/` (7 tệp, `MERGED` `c9658fe`, ghép `KeyboardHelpers.spec.js` + `platform.spec.js`, Attempt 1/4 PASS, **11/11 interface phủ 68/68 acceptance**).
    - `specs/chatwoot/output/chatwoot_ts/app_javascript_shared_custom/` (7 tệp, `MERGED` `4958200`, ghép `CustomErrors.spec.js` + `CustomEventHelper.spec.js`, Attempt 1/4 PASS, **5/5 interface phủ 13/13 acceptance**).
- **Phần 3 (*Harness Evals* & Mở khóa Cụm Vòng Phụ thuộc SCC bằng Contract):**
  - Tạo mới `engine/evals/__init__.py`, `engine/evals/harness_eval.py` (chạy `python -m engine.evals.harness_eval specs/chatwoot --stack typescript`), và `engine/tests/test_harness_eval.py`.
  - Tạo mới `specs/chatwoot/contracts.json` (cắt cạnh `app_javascript_shared_inbox → app_javascript_dashboard_inbox`, giảm cụm SCC JS từ `62 → 61`, tổng module dính vòng `130 → 129`) và duyệt contract biên `specs/chatwoot/modules/app_javascript_dashboard_inbox.spec.json`.
  - **Module Chatwoot tạo mới từ cụm SCC:** `specs/chatwoot/output/chatwoot_ts/app_javascript_shared_inbox/` (**8 tệp**, gồm Port `dashboard_inbox.ts`, `MERGED` `33a4b1c`, ghép `inboxMixin.spec.js`, Attempt 1/4 PASS, **28/28 interface phủ 107/107 acceptance**).

### 5.3. Bảng Eval Định lượng (`python -m engine.evals.harness_eval specs/chatwoot --stack typescript`)
- **Tổng kết toàn dự án:** **9/9 module `MERGED` (100%)**, **341/341 unit tests TS PASS** (121 suites, 1.53s), **263/263 acceptance cases PASS** ở Stage 5 Integration trên `main` (`33a4b1c`), Pre-CI Gate 0–2 **PASS trên 65 file**, Ruff **0 lỗi**, **76/76 pytest PASS**.
- **So sánh thực chứng `haiku` vs `opus (high)` + ghép test gốc:**

| Cấu hình | Module Merged | Tỷ lệ Pass ngay Attempt 1 | Tổng ca Acceptance PASS | Trung bình ca test / module |
|---|---:|---:|---:|---:|
| `Claude Code (haiku)` (đợt trước) | 5 / 5 (100%) | **60.0%** (3/5) | 55 | 11.0 |
| `Claude Code (opus, high)` + `@poteto` Phần 1–3 | 4 / 4 (100%) | **100.0%** (4/4) | **208** | **52.0 (gấp 4.7×)** |

### 5.4. Các sự cố phát sinh trong quá trình triển khai & Cách khắc phục
1. **Rò rỉ `retry_agents` thật vào test dùng fake agent (`test_dependent_module_is_not_built_on_a_failed_dependency`):**
   - *Nguyên nhân:* Test ghi đè `runner.agents = [("fake", ...)]` nhưng `self.retry_agents` lưu cứng từ `__init__` vẫn trỏ tới `claude opus xhigh` thật → Attempt 2 vô tình gọi Opus thật tự giải pass bài test vốn kỳ vọng fail!
   - *Cách khắc phục:* Bỏ thuộc tính `self.retry_agents` tĩnh, thay bằng `_retry_agents_for()` suy diễn động từ `self.agents` (chỉ nâng `--effort` khi `self.agents` thực sự có `claude`). Đã xác minh `test_phase_a.py` pass **18/18** và `_retry_agents_for()` trả về `None` khi override bằng fake agent.
2. **Ruff `FURB188` trong `rule_extractor.py` & `F401`/`E701` trong fake agent của `test_module_builder.py`:**
   - *Cách khắc phục:* Dùng `str.removeprefix("app/")` thay slice ternary và chuẩn hóa `__all__` / format hàm nhiều dòng trong fixture test.
3. **Quan sát trung thực từ `harness_eval` về độ nén `brief_<mod>.json` (chỉ giảm 1.2% byte: 70.5 KB vs 71.4 KB):**
   - *Nguyên nhân:* Khi Phần 2 tự sinh tới 68–107 ca Golden Acceptance cho mỗi module (`keyboard`, `inbox`), bản JSON vẫn chép toàn bộ 107 mảng `examples` (lặp khóa `"entry"`, `"input"`, `"expected"`), chiếm ~85% dung lượng brief.
   - *Hướng tối ưu tiếp theo:* Giới hạn `render_agent_brief_json()` chỉ đưa tối đa **1–2 ví dụ đại diện/luật** vào context cho coding agent (vẫn giữ **100% ca test** trong `cases.json` của bộ acceptance độc lập ngoài worktree) → sẽ cắt thêm **~60–75% dung lượng context** mà không giảm độ chặt kiểm định.

---

## 6. Đợt Nâng Cấp Tiếp Theo: Nén Brief JSON, Ưu tiên `gemini-4-hydrogen-xhigh`, Dashboard Real-Time & Docker Linux (2026-11-24)

### 6.1. Nâng cấp đã triển khai
1. **Nén sâu `brief_<mod>.json` (`engine/spec_generator/spec_store.py`):**
   - `render_agent_brief_json(spec, max_examples_per_rule=1)` giới hạn tối đa **1 ví dụ đại diện/luật** trong brief gửi AI coding agent (kèm metadata `total_examples` + `acceptance_suite_cases`) và làm phẳng mục `decisions`, trong khi **100% ca Golden Acceptance** vẫn chạy độc lập ngoài worktree.
   - Kết quả đo trên 10 spec Chatwoot: giảm từ `130,175B` xuống `82,418B` (**tiết kiệm 36.7%**, riêng `dashboard_inbox` tiết kiệm **65.4%**, `shared_inbox` tiết kiệm **40.6%**).
   - Kết quả thực chạy ở 2 module mới (`clipboard` + `document`): `13,179B` vs `22,967B` Markdown (**tiết kiệm thực tế 42.6%**).
2. **Đổi ưu tiên số 1 sang `agy` (`gemini-4-hydrogen-xhigh`) + Nâng bậc chéo Model (`engine/pipeline_runner.py`):**
   - Thứ tự mặc định mới: **`agy` (`gemini-4-hydrogen-xhigh`) ưu tiên #1** → **`claude` (`opus`, `--effort high`) dự phòng #2**.
   - Nếu Attempt 1 fail, `_retry_agents_for()` tự động kích hoạt nâng bậc chéo model kiểu `pstack /arena`: đẩy sang **`claude` (`opus`, `--effort xhigh`)** ở Attempt 2+ rồi quay vòng kiểm chéo.
   - Đồng thời `emit()` ghi telemetry dạng JSONL vào `specs/<project>/live_log.jsonl` để CLI chạy terminal/Docker tự động đẩy log real-time lên Web Dashboard.
3. **Real-Time Progress & Harness Eval Dashboard (`web/server.py`, `web/static/board.html`):**
   - Bổ sung API `GET /api/eval?project=<p>&stack=<stack>` trả về đầy đủ KPI `harness_eval`, trạng thái chạy live (`running.json`, `elapsed_s`) và tầng model mặc định.
   - Nâng cấp SSE `GET /api/pipeline/stream?project=<p>` theo dõi `live_log.jsonl` và chữ ký thư mục theo chu kỳ `0.8s`, cập nhật UI tự động không cần F5.
   - Nâng cấp giao diện Kanban (`http://127.0.0.1:8088`): thanh HUD 5 ô KPI real-time, thanh so sánh 3 model & lỗi Gate đã chặn, bộ lọc nhanh cho 187 module Chatwoot (`Đang làm / Đã duyệt / Xong`, `Tất cả`, `Sạch DAG`, `Dính vòng SCC`, `Còn câu hỏi mở`) và mặc định chọn `agy (Hydrogen XHigh) → Claude (Opus) dự phòng`.
4. **Docker Linux Sandbox & Sửa 4 lỗi tương thích chéo hệ điều hành (`Dockerfile`, `docker-compose.yml`, `.dockerignore`):**
   - Build thành công image `penta-autocli-v2:linux` (`Debian Bookworm` + Python 3.12 + Node v22.23.5 + Biome 2.6.8 + TypeScript 5.9.3).
   - Phát hiện và vá dứt điểm **4 lỗi cross-OS Windows/Linux thật** nhờ chạy trong container Linux:
     1. Biome `"lineEnding": "auto"` → đổi thành `"lineEnding": "lf"` (`gates/biome.production.json`, `biome.json`) + tự động ghi `.gitattributes` (`* text=auto eol=lf`) trong `engine/pipeline/module_builder.py` và chuẩn hóa LF cho toàn bộ repo đích (`951fca5`).
     2. `find_legacy_test_files()` không khớp đường dẫn Windows `\` trên Linux → chuẩn hóa `rel.replace("\\", "/")` (`engine/spec_generator/rule_extractor.py`).
     3. `tsc --noEmit` thiếu `@types/node` khi target nằm ngoài `/app` (ví dụ `/tmp`) → bổ sung `typeRoots` dự phòng tự dọn trong `engine/hooks/pre_ci_gate.py`.
     4. `test_biome_v2_passes_clean_typescript` trên Windows ghi CRLF → thêm `newline="\n"`.

### 6.2. Kết quả chạy đợt mới bằng `gemini-4-hydrogen-xhigh` & Đối chiếu 3 Model
- **2 module Chatwoot mới chạy bằng `agy` (`gemini-4-hydrogen-xhigh`) ưu tiên #1:**
  - `app_javascript_shared_clipboard` (`02b0aff`): **MERGED ngay Attempt 1/4**, ghép `clipboard.spec.js`, đầy đủ unit test mock `navigator.clipboard` + `ClipboardEvent`, 1/1 Golden Acceptance PASS.
  - `app_javascript_shared_document` (`d686160`): **MERGED ngay Attempt 1/4**, ghép `documentHelper.spec.js`, tự phát hiện lỗ hổng test thiếu `getDocumentDisplayPath`, **53/53 Golden Acceptance PASS**.

| Model / CLI | Module Merged | Pass ngay Attempt 1 | Tổng ca Acceptance PASS | Trung bình ca / module |
|---|---:|---:|---:|---:|
| `Claude Code (haiku)` | 5 / 5 (100%) | 60.0% (3/5) | 55 | 11.0 |
| `Claude Code (opus, high)` | 4 / 4 (100%) | **100.0%** (4/4) | **208** | **52.0** |
| **`gemini-4-hydrogen-xhigh (agy)`** | **2 / 2 (100%)** | **100.0% (2/2)** | **54** | **27.0** |
| **Tổng cộng (`chatwoot_ts` trên `main` `d686160`)** | **11 / 11 (100%)** | **81.8% (9/11)** | **317 / 317 PASS** | **28.8** |

- **Kiểm định cuối cùng trên cả Windows lẫn Docker Linux (`Linux 6.18.58.1-microsoft-standard-WSL2 x86_64`):**
  - Docker Linux `pre_ci_gate.py` trên toàn bộ **11/11 module (80 file)**: **Gate 0–2 PASS** (78 file Biome v2 + GritQL, 11/11 `tsc --noEmit`, 11/11 `node --test`).
  - `ruff check`: **0 lỗi**; `pytest`: **57/57 PASS** trên Windows và **30/30 PASS** trong Docker Linux.
  - Real-Time Dashboard (`http://127.0.0.1:8088`): xác minh trực quan qua trình duyệt **0 lỗi console / network**, hiển thị trực tiếp `LIVE SSE`, 11/187 module và 317/317 Golden Acceptance PASS.


