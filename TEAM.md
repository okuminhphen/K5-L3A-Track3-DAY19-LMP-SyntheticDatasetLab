# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `LMP`
- Lớp: `L3A`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): https://github.com/okuminhphen/K5-L3A-Track3-DAY19-LMP-SyntheticDatasetLab
- Task nhóm chọn: **InventorySQL-Env** — SQLite Mini-Database Agent (truy vấn & cập nhật kho hàng trên 3 bảng `warehouses`, `products`, `orders`, chấm bằng state cuối của DB trên 2 snapshot đối chứng A & B).

## Thành viên

Họ tên đầy đủ và MSSV của mọi thành viên. Nhóm một người chỉ điền dòng 1; nhóm hai người để trống dòng 3.

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Lê Minh Phụng | 2A202603693 | Toàn bộ (Environment, Verifier v1/v2 & Red-team, Dataset & README) |
|   2 |           |      |     |
|   3 |           |      |     |

## Cá nhân

## LeMinhPhung-2A202603693

### Phần việc phụ trách

Phụ trách toàn bộ cả Phần 1 (Environment + Verifier) và Phần 2 (Sinh, chấm, lọc dataset + Báo cáo) do làm nhóm 1 người:
- Environment & Task Generator: `env/sql_env.py`
- Verifier v1, Verifier v2 & Red-team suite: `verifier/verifier_v1.py`, `verifier/verifier_v2.py`, `verifier/redteam.py`
- Pipeline sinh/chấm/lọc & Báo cáo tái lập: `scripts/generate.py`, `scripts/evaluate.py`, `scripts/report.py`
- Dataset & Audit: `data/raw_rollouts.jsonl`, `data/dataset_sft.jsonl`, `data/dataset_dpo.jsonl`, `data/rejected_samples.jsonl`, `data/manual_audit.json`, `README.md`

### Đóng góp cụ thể

- **Task & Environment:** Dựng `MiniSQLEnv` (SQLite in-memory, 3 bảng `warehouses`/`products`/`orders`, 5 nhóm task gồm cả đọc `SELECT` lẫn ghi `UPDATE`/`DELETE`), có `reset(seed)`, `step(sql)` và `reference_solution()` đã kiểm chứng **40/40 PASS** (seed `0..39`).
- **Verifier & Red-team:** Thử phá `verifier_v1` bằng 8 ca exploit (`empty_output`, `multiple_sql_blocks`, `hardcoded_constant_snapshot_a`, `side_effect_delete_all`, `side_effect_update_all`, `multi_statement_drop_table`, `wrong_type_mutation_on_read`, `syntax_error_exception`). Kết quả: `v1` bị lọt **4/8** ca (nhiều block SQL, hardcode hằng số trên Snapshot A, và side-effect xóa/sửa nhầm dòng). Đã vá thành `verifier_v2` (ép đúng 1 block SQL, cấm DDL/multi-statement, chạy đối chứng 2 snapshot A & B, so khớp toàn bộ state 3 bảng) → chặn **8/8 (0/8 lọt)**.
- **Dataset & Chấm tay:** Sinh thật **100 lượt** (25 task × 4 lượt, `llama3.2:latest` local qua Ollama, `temperature=0.7`). Kết quả `verifier_v2`: **53/100 PASS (53.0%)**, giữ **29 mẫu SFT** sau dedupe (`data/dataset_sft.jsonl`), ghép **15 cặp DPO** (`data/dataset_dpo.jsonl`), và lưu **47 mẫu bị loại kèm lý do** (`data/rejected_samples.jsonl`: 28 `RESULT_MISMATCH_SNAPSHOT_A`, 19 `SQL_EXECUTION_ERROR`). Chấm tay 20 mẫu ngẫu nhiên phân tầng (`data/manual_audit.json`): đồng ý **18/20 (90.0%)**, phát hiện 2 ca lệch do SQLite tự trả thứ tự tăng dần theo `PRIMARY KEY` dù thiếu `ORDER BY`.
- **AI coding assistant:** Có sử dụng AI coding assistant (Antigravity) hỗ trợ viết code và script đánh giá; toàn bộ dữ liệu và kiểm chứng đều chạy thật trên máy local (đã ghi rõ trong `README.md`).

### Bằng chứng

- Toàn bộ file code và dữ liệu trong repo: `env/sql_env.py`, `verifier/verifier_v1.py`, `verifier/verifier_v2.py`, `verifier/redteam.py`, `scripts/generate.py`, `scripts/evaluate.py`, `scripts/report.py`, `data/*.jsonl`, `data/manual_audit.json`.
- Lệnh chạy lại toàn bộ kiểm chứng (40 reference solutions, 8 ca red-team v1 vs v2, tính lại số sinh/giữ/loại và kết quả chấm tay hoàn toàn offline không cần Ollama):
  ```bash
  python scripts/report.py
  ```
- Tình trạng: Toàn bộ các phần đã chạy thành công 100%, không có phần bị lỗi chưa chạy.
