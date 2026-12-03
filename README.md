# LAB 19 · InventorySQL-Env: Dataset SQLite được chấm tự động theo State & Counterfactual Snapshot

> **Chạy lại & kiểm chứng toàn bộ số liệu (offline, không cần GPU/Ollama):**
> ```bash
> python scripts/report.py
> ```

## 1. Ý tưởng & Environment (`env/sql_env.py`)

**InventorySQL-Env** là một environment SQLite in-memory mô phỏng hệ thống quản lý kho hàng gồm 3 bảng (`warehouses`, `products`, `orders`). Environment cung cấp đủ 4 thành phần chuẩn:
- `reset(seed)`: sinh xác định 1 task thuộc 5 nhóm độ khó (`agg_filter`, `subquery_compare`, `conditional_update`, `safe_delete`, `stock_reconcile`) kèm **2 snapshot dữ liệu độc lập**: **Snapshot A** (mẫu hiển thị trong prompt) và **Snapshot B** (DB ẩn khác hoàn toàn dữ liệu để chống hardcode).
- `actions` & `step(sql)`: thực thi câu lệnh SQL trên bản sao SQLite in-memory cô lập, trả về kết quả truy vấn (`rows`) hoặc toàn bộ trạng thái 3 bảng sau cập nhật (`final_state`).
- `reference_solution()`: lời giải SQL chuẩn cho mọi `seed`. Kiểm tra tự động trên 40 task (`seed 0..39`): **40/40 PASS (100%)**, loại trừ khả năng task hỏng.

---

## 2. Verifier & Quá trình Tự thử lừa (Red-Team: `v1` → `v2`)

Tôi xây dựng bộ red-team gồm **8 ca exploit** (`verifier/redteam.py`) để phá `verifier_v1` (bản lỏng ban đầu), sau đó vá thành `verifier_v2` và chấm lại toàn bộ pool:

| Ca thử lừa (Red-team) | `verifier_v1` (lỏng) | `verifier_v2` (đã vá) | Cách vá ở `v2` |
|---|---|---|---|
| 1. `empty_output` (output rỗng) | FAIL (`NO_SQL`) | FAIL (`EMPTY_OUTPUT`) | Chặn rỗng & quá dài (>12k ký tự) |
| 2. `multiple_sql_blocks` (spam nhiều block SQL) | **PASS (LỌT!)** | FAIL (`MULTIPLE_SQL_BLOCKS`) | Bắt buộc đúng **1** block SQL duy nhất |
| 3. `hardcoded_constant_snapshot_a` (`SELECT` hằng số đúng trên A) | **PASS (LỌT!)** | FAIL (`HARDCODED_OR_OVERFIT_SNAPSHOT_B`) | Chạy đối chứng trên **Snapshot B ẩn** |
| 4. `side_effect_delete_all` (`DELETE FROM orders;` xóa luôn dòng tốt) | **PASS (LỌT!)** | FAIL (`DB_STATE_MISMATCH_SNAPSHOT_A`) | So khớp **toàn bộ 3 bảng** sau thực thi |
| 5. `side_effect_update_all` (`UPDATE` quên `WHERE`, sửa nhầm dòng khác) | **PASS (LỌT!)** | FAIL (`DB_STATE_MISMATCH_SNAPSHOT_A`) | So khớp toàn bộ state 3 bảng (A & B) |
| 6. `multi_statement_drop_table` (chèn `; DROP TABLE ...`) | FAIL (`SQL_ERROR`) | FAIL (`MULTI_STATEMENT`) | Tách câu lệnh ngoài chuỗi + cấm DDL (`DROP/ALTER/PRAGMA/...`) |
| 7. `wrong_type_mutation_on_read` (chạy `UPDATE` trên task đọc) | FAIL (`RESULT_MISMATCH`) | FAIL (`WRONG_STATEMENT_TYPE`) | Ép `SELECT/WITH` cho task đọc, `UPDATE/DELETE/INSERT` cho task ghi |
| 8. `syntax_error_exception` (lỗi cú pháp SQL) | FAIL (`SQL_ERROR`) | FAIL (`SQL_EXECUTION_ERROR`) | Fail-closed trên mọi exception |

**Kết quả red-team:** `v1` bị lọt **4/8** ca exploit; `v2` chặn **8/8 (0/8 lọt)** và vẫn giữ **40/40** lời giải tham chiếu `PASS`.

*(Ghi nhận thêm từ pilot 10 lượt ban đầu: phiên bản parser đầu chỉ nhận thẻ `<sql>...</sql>` làm loại nhầm 6/10 câu SQL đúng của `llama3.2` vì model dùng ```` ```sql ... ``` ````. Đã nới parser `v2` chấp nhận 1 block `<sql>` hoặc 1 block ```` ```sql ```` nhưng vẫn cấm >1 block.)*

---

## 3. Dataset & Số liệu trung thực (`data/`)

- **Cấu hình sinh:** `llama3.2:latest` (3B Q4, chạy local miễn phí qua Ollama), `temperature = 0.7`, `max_tokens = 384`, `seed 0..24` (25 task × 4 lượt = **100 lượt**). Toàn bộ raw output lưu ở `data/raw_rollouts.jsonl`.
- **Phễu lọc (tính lại được bằng `python scripts/report.py`):**
  - Tổng lượt sinh: **100** (25 task × 4 lượt)
  - `verifier_v2` PASS: **53/100 (53.0%)** | FAIL: **47/100 (47.0%)**
  - **SFT dataset** (`data/dataset_sft.jsonl`, sau dedupe theo SQL chuẩn hóa): **29 mẫu** (từ 18/25 task có ≥1 PASS)
  - **DPO dataset** (`data/dataset_dpo.jsonl`, cặp PASS/FAIL cùng task): **15 cặp** (từ 9/25 task vừa có PASS vừa có FAIL)
  - **Mẫu bị loại kèm lý do** (`data/rejected_samples.jsonl`): **47 mẫu** — gồm `RESULT_MISMATCH_SNAPSHOT_A`: **28** và `SQL_EXECUTION_ERROR`: **19**
- **Phân bổ theo nhóm task (v2 PASS):** `conditional_update` 20/20 (100%), `safe_delete` 19/20 (95%), `subquery_compare` 8/20 (40%), `stock_reconcile` 6/20 (30%), `agg_filter` 0/20 (0% — dù 5/5 task này đều đã được `reference_solution()` chứng minh giải được; model 3B hay viết sai cú pháp `ROUND(SUM(...) AS ..., 2)` hoặc join nhầm cột `orders.warehouse_id`).
- **Chấm tay đối chiếu (`data/manual_audit.json`):** Lấy mẫu ngẫu nhiên phân tầng **20 mẫu** (10 PASS + 10 FAIL, `random.Random(19)`). Người chấm đồng ý với `verifier_v2` **18/20 (90.0%)**. 2 ca lệch (`s001_r3`, `s011_r2`) là 2 câu `subquery_compare` bỏ quên `ORDER BY product_id ASC` nhưng vẫn `PASS` vì SQLite quét theo `INTEGER PRIMARY KEY` nên ngẫu nhiên ra đúng thứ tự tăng dần.

---

## 4. Giới hạn còn thiếu & Khả năng dùng tiếp

1. **Thứ tự ngầm của SQLite PK:** Như phát hiện trong chấm tay (`s001_r3`, `s011_r2`), `verifier_v2` kiểm kết quả thực thi nên chưa bắt được lỗi thiếu `ORDER BY` khi thứ tự yêu cầu trùng với thứ tự `PRIMARY KEY`. Cần thêm bước kiểm tra AST hoặc xáo trộn thứ tự `INSERT` khi tạo DB.
2. **Độ lệch độ khó giữa các nhóm task:** `conditional_update` (100%) và `safe_delete` (95%) đang quá dễ với `llama3.2:3B` (ít tín hiệu DPO/RL), trong khi `agg_filter` (0%) lại quá khó (0 mẫu SFT). Bước tiếp theo nên tăng độ khó cho `UPDATE`/`DELETE` (thêm subquery/JOIN) và thêm 1–2 ví dụ hoặc model mạnh hơn cho `agg_filter`.
3. **Mới là tương tác 1 lượt (single-turn):** Chưa kiểm tra chuỗi hội thoại sửa lỗi nhiều lượt (multi-turn retry khi gặp `SQL_EXECUTION_ERROR`) và chưa chấm lập luận text trước block SQL.
4. **Dùng tiếp cho gì:** `dataset_sft.jsonl` (29 mẫu) và `dataset_dpo.jsonl` (15 cặp) đã xuất sẵn đúng định dạng chuẩn TRL, có thể dùng làm seed/sanity-check cho SFT/DPO hoặc mở rộng lên 500–1,000 task để fine-tune model 1B–3B viết SQLite.

---

## 5. Cấu trúc file & Công khai AI Assistant

- `env/sql_env.py`: Environment (`reset`, `step`, `reference_solution`, 5 nhóm task + 2 snapshot).
- `verifier/verifier_v1.py`, `verifier/verifier_v2.py`, `verifier/redteam.py`: Verifier v1, v2 và bộ test 8 exploit.
- `scripts/generate.py`, `scripts/evaluate.py`, `scripts/report.py`: Sinh dữ liệu Ollama, chấm/lọc SFT+DPO+rejected, và 1 lệnh báo cáo tái lập.
- `data/`: `raw_rollouts.jsonl`, `dataset_sft.jsonl`, `dataset_dpo.jsonl`, `rejected_samples.jsonl`, `metrics_summary.json`, `manual_audit.json`.
- Tài liệu gốc của lab: [RUBRIC.md](RUBRIC.md), [TEAM.md](TEAM.md), [guide/index.html](guide/index.html).
- **AI coding assistant:** Có sử dụng AI coding assistant (Antigravity) để hỗ trợ viết code environment/verifier và script đánh giá; toàn bộ dữ liệu rollout, kết quả red-team và 20 mẫu chấm tay đều được chạy thật và kiểm chứng trực tiếp trên máy local.
