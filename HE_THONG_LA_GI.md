# PentaAutoCLI-CD v2 — Hệ thống này dùng để làm gì?

> Viết ngày 2026-11-19, dựa trên việc đọc code thật (`engine/`, `web/`, `gates/`) và chạy thử các lệnh. Mục nào là **thực trạng code** thì ghi rõ, mục nào là **ý định thiết kế** (trong README / bản đề xuất) cũng ghi rõ.

---

## 1. Một câu

**Một "xưởng" lấy hệ thống phần mềm cũ bất kỳ (Java, COBOL, VB6, ASP, PL/SQL, PHP, Python, ERP…, kể cả mã Shift_JIS của hệ thống Nhật), cắt nó thành từng module, cho AI viết lại sang stack hiện đại (Rust / Laravel / Go / TypeScript / Python), rồi dùng cổng kiểm tra tự động (Pre-CI/CD Gate) chặn mọi code lỗi trước khi được commit.**

Nói gọn: *đọc code cũ → AI viết lại → máy tự kiểm tra → chỉ code sạch mới được vào Git.*

---

## 2. Nó giải bài toán gì?

Dùng AI để chuyển đổi một hệ thống cũ lớn thường hỏng ở 3 chỗ:

| Vấn đề | Cách hệ thống xử lý |
|---|---|
| Nạp cả repo vào AI → tốn token, AI "lạc đề", bịa | Phân tích tĩnh 0 token (Tree-sitter, SQLGlot) rồi **cắt theo module** (Repomix) — mỗi lần AI chỉ thấy 1 module |
| AI không biết nghiệp vụ / ràng buộc → tự bịa yêu cầu | Sinh **spec từng module** (`specs/.../spec_<module>.md`) làm hợp đồng |
| Code AI viết trông ổn nhưng lỗi ngầm (secret, `eval`, `any`, promise quên `await`, stub `TODO`, test giả) | **Pre-CI/CD Gate**: chạy linter/compiler/test **thật** trên máy, FAIL thì chặn commit |

---

## 3. Luồng chạy (pipeline)

File điều phối: `engine/pipeline_runner.py` (`AsyncPipelineRunner.run`). Khởi chạy từ `cli.py` hoặc Web dashboard `web/server.py` (SSE stream tiến độ realtime).

| Stage | Làm gì | File chính | Thực trạng code |
|---|---|---|---|
| 0 | Nhận repo nguồn (`repos/`), nhận diện cấu trúc | `pipeline_runner.py` | Có |
| 1 | Phân tích tĩnh: hàm, class, lời gọi, bảng SQL, khoá ngoại → `graph.json` | `engine/core/*` | Có (Python/JS bằng Tree-sitter, PHP chủ yếu regex) |
| 2 | Cắt repo thành `slice_<module>.xml` | `engine/slicer/repomix_slicer.py` | Có |
| 3 | Sinh spec mỗi module từ template Jinja2 | `engine/spec_generator/` | Có, nhưng chưa hỏi người dùng chốt |
| 4 | AI CLI (`agy`) viết code thật trong git worktree riêng + vòng tự sửa | `engine/pipeline/module_builder.py` | Có (mục 6) — chưa chạy thử với `agy` thật |
| 5 | **Pre-CI/CD Gate** (4 cổng) | `engine/hooks/pre_ci_gate.py` | Có, chạy tool thật |
| 6 | `git add` + `git commit` nếu Gate PASS | `pipeline_runner.py:~818` | Có (thư mục hiện tại chưa phải git repo nên bước này chưa có tác dụng) |

---

## 4. Pre-CI/CD Gate — trái tim của hệ thống

```
python engine/hooks/pre_ci_gate.py <thư_mục>     # exit 0 = PASS, exit 1 = FAIL
```

| Cổng | Kiểm tra | Tool |
|---|---|---|
| **Gate 0** — Bảo mật & chính sách | Secret hardcode, SQL hỏng/không hợp lệ, `eval()/exec()`, stub `NotImplementedError` | gitleaks (nếu có, không thì scanner regex có sẵn), SQLGlot, ast-grep (`gates/ast-grep-rules/`) |
| **Gate 1** — Biome v2 | JS/TS/JSON/CSS: `any`, `console.log`, `eval`, promise trôi nổi, biến thừa, TODO, format | Biome v2 + plugin GritQL (`gates/biome-plugins/`), cấu hình `gates/biome.production.json` |
| **Gate 2** — Toolchain & test thật | Python: AST + ruff + pytest · Rust: cargo · Go: go · PHP: php -l · TS: tsc (khi có `tsconfig.json`) | Tự nhận diện theo file, hoặc `--stack` |
| **Gate 3** — Độ khớp hành vi (REA) | So bản mới với bản cũ (endpoint, contract) | `rea` — chỉ chạy khi truyền `--rea-evidence <file.json>` |

**Trạng thái mỗi cổng:** `PASS` · `FAIL` · `SKIPPED_NO_FILES` (không có file loại đó — bình thường) · `SKIPPED_TOOL_MISSING` (thiếu tool — **không được coi là đạt**).

Khi FAIL, phần **"Blocked Diagnostics (Agent Feedback)"** là danh sách lỗi gọn (file:dòng, rule, thông điệp) — thiết kế để sau này đẩy ngược cho AI tự sửa (Pha 2).

### Cách đọc kết quả
- `bad_ai_output` → **FAIL (exit 1)**: đúng, vì mọi lỗi cài sẵn đều bị bắt.
- `clean_production_output` → **PASS (exit 0)**: đúng, không báo nhầm trên mẫu sạch.
- Cả hai cùng đúng mới chứng minh gate *phân biệt được* tốt/xấu (một gate luôn FAIL cũng "qua" được bài test thứ nhất).

---

## 5. Độ tin cậy của Gate — đã kiểm chứng gì, đã sửa gì

**Đã kiểm chứng (2026-11-19):** fixture xấu → FAIL, fixture sạch → PASS, 7/7 test `engine/tests/test_pre_ci_gate.py` pass.

**Lỗi đã sửa hôm nay — "fail-open" khi thiếu tool:**
Trước đây, nếu máy không có `ruff` hoặc `ast-grep`, các kiểm tra đó bị **bỏ qua im lặng** và gate vẫn báo PASS. Thử nghiệm: file chỉ có `return eval(expr)`, giấu tool khỏi PATH → **PASS, exit 0** — kể cả khi bật `--strict-tools`. Tệ hơn, Stage 5 trong pipeline gọi gate ở chế độ không strict, nên code đó sẽ được **auto-commit**.

Đã sửa trong `engine/hooks/pre_ci_gate.py`:
1. Thiếu ast-grep (khi có file Python) → Gate 0 = `SKIPPED_TOOL_MISSING`, ghi rõ "rules were NOT checked".
2. Thiếu ruff → kiểm tra Python = `SKIPPED_TOOL_MISSING`.
3. Gate 2: một stack PASS không còn che được stack khác thiếu tool.
4. **Mặc định giờ là strict**: thiếu tool ⇒ tổng thể FAIL. Muốn nới lỏng khi debug cục bộ: `--allow-missing-tools`.
5. Test hồi quy: `test_missing_python_policy_tools_never_fake_pass`.

Sau khi sửa: cùng ca trên → **FAIL, exit 1**.

**Còn chưa kiểm chứng:** Gate 3 với evidence REA thật; stack Rust/Go/PHP trên đủ ca; chế độ `--staged-only`. gitleaks chưa cài nên Gate 0 đang dùng scanner regex (yếu hơn).

---

## 6. Stage 4 — AI viết code thật (cập nhật 2026-11-19)

Trước đây AI chỉ viết "suy luận", code lấy từ template CRUD cố định. Đã thay bằng `engine/pipeline/module_builder.py`:

1. `outputs/<dự_án>/` là **một git repo riêng**; mỗi module chạy trong **git worktree riêng** (`outputs/.worktrees/<dự_án>/<module>`, nhánh `ai/<module>`).
2. `agy` chạy với `cwd` = worktree đó, được chỉ đường tới **spec đầy đủ + slice XML** (qua `--add-dir`, không nhét vào dòng lệnh — Windows giới hạn ~32K ký tự) và **tự ghi file**.
3. Chạy Pre-CI Gate trên worktree. Gate 2 phải thật sự chạy compiler/test (không có test = chưa đạt).
4. FAIL → gửi lỗi của gate lại cho AI sửa, **tối đa 3 vòng**.
5. PASS → commit + merge vào `main` của repo output, xoá worktree. Vẫn FAIL → giữ worktree, trạng thái **NEEDS_HUMAN_REVIEW**, kèm lệnh hoàn tác 1 dòng. `main` không bao giờ nhận code chưa qua gate.
6. Chạy lại: module đã `MERGED` được giữ nguyên (trừ khi bật force-live hoặc chọn Module Đích).

Kiểm chứng bằng AI giả (`engine/tests/test_module_builder.py`): lần 1 viết `eval()` → gate FAIL → AI sửa → PASS → merge; trường hợp AI không sửa được → 4 lượt, không lọt vào `main`. **Chưa chạy với `agy` thật** — xem mục 8.

## 6a. Spec có cấu trúc + cổng duyệt (Stage 3)

- Spec mỗi module là `specs/<dự_án>/modules/<module>.spec.json` (nguồn sự thật) + `spec_<module>.md` (bản AI viết code đọc, render từ JSON).
- **Facts** lấy từ kết quả quét (0 token). **Luật nghiệp vụ** do AI (Claude, dự phòng agy) trích, mỗi luật bắt buộc có `file:dòng`; máy kiểm lại từng trích dẫn mỗi lần chạy, sai → gắn ⚠. Kèm ví dụ input → kết quả và **câu hỏi mở** cho kỹ sư.
- **Plan**: module không đụng bảng nào → `persistence: none` → AI không được thêm database/repository.
- Pipeline **dừng ở `WAITING_REVIEW`** trước Stage 4. Duyệt: `python cli.py approve --project <dự_án> --module <module>` (hoặc `--all`), hoặc `POST /api/specs/approve`.
- Duyệt = khoá mã băm của bản spec. Sửa spec sau khi duyệt (JSON, dashboard, hay sửa thẳng file .md) → `CHANGED_AFTER_APPROVAL` → phải duyệt lại; code đã merge từ bản cũ không được dùng lại.
- Stage 3 không bao giờ ghi đè luật/plan/câu trả lời của kỹ sư, cũng không ghi đè file .md đã sửa tay.
- AI viết code chỉ nhận **bản sao** spec, không sửa được spec gốc.
- **Test chấp nhận từ spec** (`engine/hooks/acceptance.py`): spec khai báo `interface` (hàm công khai, ví dụ `from juchu import calc_juchu_kingaku(suryo, tanka)`) và mỗi ví dụ có dạng `{entry, input, expected: {value} | {error}}`. Pipeline sinh bộ test từ các ví dụ đó, đặt **ngoài worktree** (AI không thấy, không sửa được), chạy sau gate. Merge chỉ khi gate **và** test chấp nhận cùng PASS; FAIL thì gửi lỗi cụ thể (ca nào, kết quả gì, mong đợi gì) cho AI sửa. Ví dụ chưa đúng định dạng được gắn ⚠ "not executable" trong spec. Hiện chỉ hỗ trợ stack Python.

## 6a2. Pha A — repo lớn & chỗ kỹ sư tinh chỉnh (2026-11-19)

**Repo lớn** (`engine/core/module_splitter.py`):
- Chia module theo cây thư mục/package: bỏ qua chuỗi một nhánh (`src/main/java/jp/co/acme`), tầng rẽ nhánh đầu tiên thành module. Thư mục phẳng quá lớn → cắt bằng **Louvain** (networkx) theo việc file nào tham chiếu file nào. Mỗi module ≤ 40 file. Tên vỏ (`main`, `java`, `src`…) luôn được thay bằng tên package thật.
- Phụ thuộc giữa module: từ import (kể cả Java `a.b.c`) + tham chiếu tên class/file.
- Graph **không còn cắt âm thầm xuống 15 module**. Chế độ tự động xử lý 15 module lớn nhất và liệt kê phần bỏ qua; `cli.py run --max-modules 0` = tất cả; `--module X` chạy riêng X.
- Slice chứa **đủ file** của module; trích luật đọc **100% dòng** theo từng phần (chunk), file dài cắt theo dải dòng giữ số dòng thật. Đo trên repo Java 1500 file: 60 module, 1500/1500 file, 55.500/55.500 dòng.
- Trích luật và build theo **thứ tự phụ thuộc**; module gọi sang module khác nhận interface + luật của module đó (lúc trích luật) và được dặn dùng lại module đã migrate (lúc viết code).

**Kỹ sư tinh chỉnh ở đâu**: chỉ trong `<module>.spec.json` (sửa file, `cli.py answer`, hoặc dashboard — dashboard giờ ghi vào JSON). File `.md` luôn sinh từ JSON; sửa tay `.md` → được sao lưu `*.hand-edited-*.bak` rồi thay bằng bản từ JSON, kèm cảnh báo. Câu hỏi mở có ô trả lời (`cli.py answer --project P --module M --q N --text "..."`), câu trả lời thành mục **Engineer decisions (binding)** trong spec. `approve` render lại trước khi khoá, và **từ chối nếu còn câu hỏi chưa trả lời** (vượt qua bằng `--force`, có ghi lại).

## 6a3. Pha B — Kanban, task từ spec, MCP (2026-11-19)

- **Trang `/board`** (link từ dashboard): 7 cột Backlog → Spec nháp → Bị chặn → Đã duyệt → AI đang làm → Cần người xem → Xong. Bấm thẻ để xem task, trả lời câu hỏi, duyệt, chạy lại module, hoàn tác worktree.
- **Task tự sinh từ spec** (`engine/spec_generator/board.py`): 1 task / hàm interface, / luật, / phụ thuộc. Task luật **tự đóng** khi mọi ca test chấp nhận của luật đó PASS trên build từ đúng spec đang duyệt; luật không có ví dụ = "kiểm tay".
- Bảng **chỉ là góc nhìn**, không lưu trạng thái riêng: thẻ chỉ đổi cột khi pipeline kiểm chứng xong, kéo tay không làm "giả" tiến độ.
- **MCP server** `engine/mcp_server.py` (đăng ký: `claude mcp add penta-spec -- python <repo>/engine/mcp_server.py`): `list_modules`, `get_spec`, `answer_question`, `upsert_rule`, `set_plan_notes`. **Không có tool duyệt** — duyệt luôn là việc của người (bảng hoặc `cli.py approve`). Sửa qua MCP sau khi duyệt → phải duyệt lại.
- Chạy web: `python -m uvicorn web.server:app --port 8080` trong thư mục `penta-autocli-v2`, mở `http://localhost:8080/board`.

## 6a4. Test chấp nhận đa ngôn ngữ + kiểm tích hợp (2026-11-19)

- Python: test gọi thẳng `from <module> import <hàm>`. **Rust / Go / TypeScript / PHP**: module phải có một **cổng `acceptance`** đọc JSON từng dòng từ stdin `{"id","entry","input"}` và in `{"id","value"}` hoặc `{"id","error"}` — cùng một bộ ca test từ spec chấm mọi ngôn ngữ (`engine/hooks/acceptance.py`). Vị trí cổng: Rust `<m>/src/bin/acceptance.rs`, Go `<m>/cmd/acceptance/main.go`, TS `<m>/acceptance.ts` (Node `--experimental-strip-types`), PHP `acceptance/<m>.php`. Thiếu cổng / thiếu toolchain → FAIL, không bao giờ PASS.
- **Kiểm tích hợp**: sau khi gộp, Stage 5 chạy lại test chấp nhận của **mọi** module đã merge trên `main`.
- **Không build module khi phụ thuộc chưa merge** (trạng thái `BLOCKED`), tránh AI tự viết bản sao logic của module phụ thuộc.
- Worktree đặt tên `wt-<module>` (không trùng tên module), phản hồi gate lọc bỏ dòng tiến trình (`Compiling…`) và giữ nguyên nhiều dòng để AI thấy lỗi thật.
- Đã chạy thật: Haiku → **Rust**, 2 module phụ thuộc, `juchu` dùng `zeikin = { path = "../zeikin" }`; khớp Java 11/11 ca trong spec và 13/13 ca ngoài spec.

## 6a5. Chạy thử trên Odoo 17.0 thật (2026-11-20)

- Repo: sparse checkout 9 addon (sale, sale_management, sale_margin, purchase, stock, sale_stock, purchase_stock, product_margin, account) — 1.444 file, 155k dòng Python, 29k dòng XML.
- Lỗi lộ ra & đã sửa: tên module vô nghĩa (`models_1`, `tests_1`) → tên có tiền tố addon; test/JS/demo/i18n bị coi là module → tách ra và báo cáo; **0 bảng** (Odoo dùng ORM) → dùng `OdooFullAstScanner` (chế độ `quiet`) nhận **163 bảng** và gán cho từng module. Kết quả: 41 → 20 module có nghĩa.
- `sale_margin` (Haiku, Python): spec 13 luật / 0 trích dẫn sai / 11 câu hỏi; **không có interface** vì logic Odoo nằm trong phương thức ORM nội bộ (`_compute_*`) — kỹ sư (demo) khai báo hàm thuần; build PASS lượt 2; khớp công thức Odoo 8/8 ca spec + 11/11 ca ngoài spec.
- Chưa giải quyết: luật trong XML (view, record rule, ACL), interface cho framework ORM phải khai báo tay, chưa có công cụ sửa interface.

## 6b. Nhận mọi loại hệ thống cũ (không chỉ ERP/Odoo)

- Quét thêm ngôn ngữ legacy phổ biến ở Nhật: **Java/JSP, C#, VB.NET, VB6 (.bas/.cls/.frm), Classic ASP, COBOL, Delphi, PL/SQL** (trích tên hàm/class bằng regex — đủ để cắt module; AI đọc toàn bộ source).
- Đọc đúng **Shift_JIS (cp932) và EUC-JP** — comment/định danh tiếng Nhật không còn bị lỗi font khi gửi cho AI.
- Bỏ danh sách cứng 5 module ERP (`sale, account, crm, stock, purchase`): quét toàn repo; repo quá lớn thì tự xử lý 15 module lớn nhất và **liệt kê rõ** module bị bỏ qua.
- Bỏ dữ liệu giả (bảng `stalls/messages…`, module `app/database…`): không nhận diện được gì thì **dừng và báo lỗi**.
- UI không còn mặc định "Odoo" — ô nhập là "Hệ thống cũ bất kỳ (Java · COBOL · VB · PHP · ERP)".

**Giới hạn còn lại:** Java kiểu Maven (`src/main/java/jp/co/...`) đang gom thành 1 module lớn; file XML/CSV cấu hình (view, phân quyền) chưa đưa vào slice; spec vẫn sinh từ template và chưa có bước kỹ sư duyệt.

---

## 7. Quan hệ với `TECHNICAL_ARCHITECTURE_BLUEPRINT.md` (thư mục cha)

File đó mô tả một hệ thống **khác**: "Công ty tự hành 137 AI Agents" (Company Brain, Jev engine, 7 phòng ban, duyệt qua Slack/Telegram). Trong `engine/` không có code nào nối tới nó. Có thể hiểu PentaAutoCLI là **công cụ xây phần mềm**, còn blueprint là **một sản phẩm** có thể được xây bằng công cụ đó — nhưng hiện hai cái độc lập.

---

## 8. Lệnh hay dùng

```
python engine/hooks/pre_ci_gate.py gates/fixtures/bad_ai_output          # phải FAIL
python engine/hooks/pre_ci_gate.py gates/fixtures/clean_production_output # phải PASS
python engine/hooks/pre_ci_gate.py <dir> --json                           # báo cáo máy đọc
python engine/hooks/pre_ci_gate.py <dir> --allow-missing-tools            # chỉ khi debug
cd engine && python -m pytest tests/test_pre_ci_gate.py --basetemp ../.pytest_tmp_verify
```

Ghi chú Windows: pytest cần `--basetemp` nằm **trong** project (thư mục temp mặc định bị `PermissionError`; temp ngoài project làm Biome không phân tích type-aware → test `noFloatingPromises` fail).

`lefthook.yml` nối gate vào `pre-commit` (`--staged-only`) và `pre-push` (`. --stack python`) — cần thư mục là git repo và đã chạy `lefthook install`.

---

## 9. Thứ tự ưu tiên tiếp theo (đề xuất)

1. **Nối Stage 4 thật**: gửi spec + slice đầy đủ cho AI, để AI **ghi file** vào thư mục output riêng (worktree), bỏ template `_ensure_clean_module_files` (hoặc chỉ giữ làm fallback có đánh dấu rõ). Không làm bước này thì Gate chỉ đang canh template.
2. **Vòng tự sửa (Pha 2)**: FAIL → đẩy `failed_diagnostics_prompt` lại cho AI, tối đa 3 vòng, rồi chuyển `NEEDS_HUMAN_REVIEW`.
3. `git init` + `lefthook install` để Stage 6 và hook thực sự hoạt động.
4. Cài gitleaks; thêm fixture xấu/sạch cho từng rule và từng stack.
5. Sau đó mới tới Wizard hỏi theo sản phẩm (Pha 3) và REA parity (Pha 4).

---

## 10. Định vị lại & Sửa lỗi chạy thật `agy` CLI (2026-11-20)

- **Định vị chính thức:** *Human-in-the-Loop Spec-Driven Module Modernization Workbench* — không quảng bá tự động hóa 100% monolith ERP có vòng phụ thuộc; tập trung vào quy trình 4 bước: *Tách Bounded Context sạch DAG → Kỹ sư duyệt Spec JSON + ca test → AI viết code trong git worktree → Pre-CI Gate + Spec Acceptance mới được merge*.
- **Bounded-Context Gate (chống deadlock phụ thuộc vòng):** `module_splitter.bounded_context_summary` tìm Strongly Connected Components (vòng DAG) bằng NetworkX; `cli.py split`, `/api/split`, Kanban `/board`, và `pipeline_runner.py` (trước Stage 4) cùng đánh dấu và chặn các module dính vòng (`BLOCKED_CYCLE`) để chỉ xuất Spec cho kỹ sư tách interface hoặc gộp cụm thay vì đốt token build vòng lặp chết.
- **Vá chuỗi lỗi `agy` CLI & SQL Gate sau chạy thử `agy_probe`:**
  1. Cách ly `.readonly-context-<module>` (`chmod` read-only + dọn file lạc trước mọi lượt + gắn đường dẫn tuyệt đối `wt-<module>`) và sửa kiểm tra worktree rỗng (`_has_code_files`) trong `module_builder.py` (không dùng `or acceptance_cases` che lỗi chưa ghi file).
  2. Loại trừ PEP 257 docstrings trong `validate_sql.py` để văn bản mô tả như `"Select the applicable..."` không kích hoạt false-positive `sqlglot/invalid-sql`.
  3. Bỏ cắt cụt `prompt[:24000]` trong `rule_extractor.py` (ghi prompt >20K ra file tạm trong `cwd`), đọc JSON wrapper `response` của `agy --output-format json`, thêm retry khi CLI lỗi tạm thời và lưu checkpoint từng chunk (`.extract_ckpt_<mod>.json`).
  4. Chuẩn hóa thống kê Stage 4/5 (`tests_passed = 0` khi Gate 2 chưa từng `PASS` trên nhánh `main`).

---

## 11. Kiểm toán toàn hệ thống & Chạy thử chuyển đổi Chatwoot → TypeScript (2026-11-22)

Xem báo cáo chi tiết tại `CHATWOOT_AUDIT_AND_MIGRATION_REPORT.md`. Tóm tắt các sửa lỗi và kết quả thực chứng:

- **Sửa lỗi Stage 1 trên repo đa ngôn ngữ (Rails + Vue/JS/TS):**
  - Khoanh vùng `reference_edges()` và `graph_builder.py` theo `lang_family()` + lọc `_GENERIC_STEMS`: giảm **1.209 → 0** cạnh phụ thuộc giả xuyên ngôn ngữ trên `repos/chatwoot`, tách cụm vòng 145 module thành 2 SCC thuần runtime (`62` JS/Vue + `68` Ruby) và giải phóng **57 module DAG-sạch**.
  - Bổ sung `_parse_rails_schema()` trong `graph_builder.py`: nhận diện **112 bảng PostgreSQL thực** từ `db/schema.rb` (trước đó là `0`).
  - Lọc file phi-nghiệp-vụ (`specs/`, `*.story.*`, `vitest/vite/tailwind`, `rubocop`, `docker`, `.github`, `.circleci`, `docs`, `swagger`), sửa quét `<script>` trong `.vue`, hỗ trợ `.mjs/.cjs/.mts`, sửa lặp tiền tố tên module.
- **Sửa lỗi Gate, Self-Healing & Multi-CLI:**
  - Cài local `typescript@^5.9.3`, `@types/node`, `markdown-it@^14.3.3`, `markdown-it-link-attributes@^4.0.1` + `@types/*`; nâng cấp Gate 2 TypeScript chạy cả `tsc --noEmit` và `node --experimental-strip-types --test`; đưa `SKIPPED_TOOL_MISSING` vào `_build_diagnostics_prompt()` khi `strict_tools=True`.
  - Bật `auto_fix=True` (Biome) trong `module_builder.py`, cô lập `{module}/tsconfig.json` & `{module}/package.json` theo từng module, thêm `--strict-mcp-config --tools Read,Write,Edit,Glob,Grep` cho `claude` CLI (khắc phục lỗi treo >6 phút và rò rỉ MCP), mở rộng Stage 5 integration kiểm tra toàn bộ module đã merge trên `main`.
  - Ghi spec atomic (`fsync` + `os.replace`) và tự cách ly file hỏng `\x00` sang `*.corrupt` trong `spec_store.py`; nạp `contracts.json` trong `board.py`/`cli.py inspect`; mặc định tái sử dụng module `MERGED` (cờ `--force-rebuild`).
- **Kết quả chạy thử `repos/chatwoot` → `specs/chatwoot/output/chatwoot_ts/` (`engineer-antigravity` đọc, trả lời 41/41 câu hỏi và ký duyệt 5/5 module):**
  - **5/5 module `MERGED` vào `main` (`f02ed64`):** `app_javascript_shared_validator` (28/28), `app_javascript_shared_cache` (5/5), `app_javascript_shared_mitt` (3/3), `app_javascript_dashboard_snackbar` (4/4 — tự sửa lỗi import liên module ở Attempt 2/4), `app_javascript_shared_markdown` (15/15 — dùng `markdown-it` thực, tự sửa lỗi kiểu TS ở Attempt 2/4).
  - **Kiểm chứng tổng hợp:** Pre-CI Gate 0–2 `PASS` (36 file), **202/202 unit tests PASS** (`node --test`), **55/55 acceptance cases PASS** ở Stage 5 Integration trên `main`, `ruff check` 0 lỗi, và **72/72 pytest PASS** trên toàn bộ `engine/tests`.
