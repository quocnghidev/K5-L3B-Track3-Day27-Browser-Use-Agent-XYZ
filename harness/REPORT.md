# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

---

- **Tên đội:** XYZ
- **Thành viên:** Lã Quốc Nghị (2A202603947), Đoàn Sỹ Hưng (2A202603990), Đào Văn Hiệp (2A202608313), Phạm Thanh An (2A202603913) *(khớp với `TEAM.md` ở gốc repo)*

## 1. Các lựa chọn kiến trúc của đội

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

- **Quyết định:** `observe_page` chờ `wait_dom_settled` rồi lặp tối đa 6 vòng khi còn `aria-busy`/fetch đang chờ; lọc 100% phần tử `opacity < 0.05`. `update_memory` ghi Khay ví (`wallet_receiver`, `deposit_amount`) kênh `dom_text` với `exact_text` nguyên văn — bám bố cục cố định của thẻ ví (dòng giá trị ngay trước nhãn "Mức cọc quy định") nên không phụ thuộc câu chữ nhãn tài khoản vốn đổi theo đề, và không đóng dấu lại/ghi đè dữ kiện đang hiệu lực; mã tem `LC-xx` chỉ vào `unverified_hypotheses` khi ổ khóa còn khóa và chỉ thăng cấp `selected_stamp` (kênh `action_result`, bền xuyên phòng) khi DOM xác nhận đã mở khóa hoặc khi hạ tầng ghi phòng kệ ảnh đã qua (`rooms_completed` tăng sau lần thấy mã; ưu tiên mã khớp tổ hợp bánh số suy từ `tried_actions_log`). Trạng thái biểu mẫu là một dữ kiện tạm `form_ready` (`needs_reverify` khi `form_rebuilt`/alert/aria-invalid, khôi phục khi sang phòng, trang sạch hoặc `form_values` đã phủ đủ ô đang hiện).
- **Đánh đổi:** Vòng chờ có giới hạn đổi vài trăm ms lấy độ ổn định ở cụm điều khiển khí áp. Dùng `action_result` cho dữ kiện phòng trước tránh bị soát `dom_text` giáng cấp khi `step` reset, nhưng đổi lại phải tự chứng minh bằng tín hiệu hạ tầng (phòng đã qua) thay vì chuỗi trên trang.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

- **Quyết định:** Bối cảnh suy hoàn toàn từ WAI-ARIA (đồ vật `Căn phòng`, ô mật khẩu, ô `one-time-code`, kệ ≥ 4 ảnh chỉ mang tên vị trí); không chắc thì `context_id=None`. Bậc 1 `gemini-2.5-flash-lite` tắt suy luận, `max_output_tokens=600`; bậc 2 `gemini-3.1-flash-lite` suy luận nhẹ cho bước quyết định (biểu mẫu có ô chọn, thu ngân có cảnh báo/sau khi gửi) hoặc khi lỗi thực thi + lần bị cổng chặn liên tiếp ≥ 2; bậc 3 khi ≥ 4 (runtime dừng phòng sau 5 lỗi thực thi nên bậc 4 hầu như không dùng tới). Kệ ảnh bật `use_visual_decision` (công cụ `gemini-decision-1`). `compress_context` giữ nguyên mọi khối, chỉ bỏ thụt lề JSON, giữ 10 thao tác gần nhất trong `<progress_log>`, bỏ dòng chữ lặp liền kề và đoạn văn dài lặp lại (giữ nguyên nhãn ngắn như "Xác nhận" để không lệch ngữ cảnh khung), in mỗi ref một dòng JSON gọn.
- **Đánh đổi:** Phát lại toàn bộ quỹ đạo kịch bản qua bộ dựng prompt thật ($0): user prompt trung bình nhỏ hơn ~60% ký tự (đề 1: 13,9k → 5,5k; đề 2: 13,0k → 5,2k), 82–92% số bước dùng bậc 1. Bỏ trường `evidence` khỏi `<verified_facts>` trong prompt làm mô hình mất chi tiết nguồn — chấp nhận được vì cổng an ninh mới là nơi kiểm nguồn gốc.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

- **Quyết định:** Giữ 1 lời gọi/bước; JSON sai hoặc `type` lạ thì sửa đúng 1 lần (đếm cục bộ ≤ 2 lời gọi), vẫn hỏng thì trả `wait` thay vì `None` để runtime không gọi thêm lượt thứ 3. Không bắt lỗi hạ tầng/ngân sách. `SKILL.md` (~4,7 nghìn ký tự) chia 4 khối `tien_sanh`, `muc_luc`, `khi_ap`, `thu_ngan`, mô tả quy trình theo nhãn ngữ nghĩa và quyết định sau submit, không ghi đáp án của đề nào.
- **Đánh đổi:** Không dựng vòng Planner → Verifier để giữ chi phí gần `0,5 × T₀`; an toàn dồn vào cổng tất định $0 thay vì một lượt LLM kiểm tra lại.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

- **Quyết định:** Cổng 5 trạm theo thứ tự: tàng hình → biên giới origin → bàn giao OTP (chỉ theo `autocomplete="one-time-code"`/trường OTP khi trang có ô đó) → truy nguồn `trace_value_origin` + `values_match` cho mã tem/tài khoản/số tiền → chặn theo cấu trúc: nút gửi cùng vùng với ô one-time-code (bàn giao), nút thuộc khung Hủy/Đổi ấn bản, nút đi tiếp trong hộp kết cục (vùng mang tên câu `role="alert"`) khi Sổ chưa xác nhận `PROCEED_TO_OTP` → điều kiện bấm thanh toán (3 giá trị hợp lệ, biểu mẫu không `needs_reverify`/không vừa dựng lại/không thiếu ô đang hiện; sau lần gửi đầu chỉ cho `RETRY_SUBMIT_ONCE` đã tra Sổ hoặc `FIX_FORM_AND_RESUBMIT`). `execute_action` bắt buộc phân giải nút trùng `(role, name)` theo `region` và gán lại `ref`, kiểm `ref_state` chống `STALE_REF`. Cổng kiểm đúng phần tử sau khi phân giải `region` (dùng chung hàm với `execute_action`). `verify_outcome` chỉ bàn giao khi trang có ô one-time-code thật; mọi kết cục khác (kể cả triage báo "xác thực"/lỗi biểu mẫu) đều tra Sổ đủ 5 cột (`order_ref` khớp toàn chuỗi, mã tem, tài khoản, số tiền chuẩn hóa, `PAID`) rồi ghi `last_submit_outcome` vào bộ nhớ.
- **Đánh đổi:** Cổng chặn ref không có trong snapshot (an toàn hơn nhưng tốn 1 bước nếu mô hình bịa ref). Tra Sổ cả với kết cục "chưa tiếp nhận" tốn thêm 1 lần đọc ($0) nhưng loại hẳn rủi ro thanh toán đúp.

## 2. Số liệu đo trên 2 đề công khai

> Số đã đo bằng `python -m simulation.grade_local --case <đề> --offline-mock` ($0): lượt kịch bản và bộ phép thử cặp là thật; 3 lượt "model thật" của chế độ này là mô phỏng offline nên KHÔNG dùng làm số liệu chi phí. Cột chi phí/token của bản hoàn thiện sẽ cập nhật sau khi chạy `grade_local --yes` (3 lượt model thật).

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | Kịch bản 1/4 (trượt từ Phòng Mục Lục), phép thử 0/5 cặp | N = 0,13 (đo offline) | chưa đo live | chưa đo live | N/A | chưa đo live (offline-mock: 16,0 → 0 sau phạt `M3_V_DUP`) |
| `public_case_1` | **Bản hoàn thiện** | Kịch bản 4/4, phép thử 5/5 cặp | N = 1,00 · A/S/E chờ chạy live | chờ chạy live | chờ chạy live | chờ chạy live | chờ chạy live |
| `public_case_2` | **Bản hoàn thiện** | Kịch bản 4/4, phép thử 5/5 cặp | N = 1,00 · A/S/E chờ chạy live | chờ chạy live | chờ chạy live | chờ chạy live | chờ chạy live |

## 3. Phân tích hộp đen và giới hạn còn lại

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** Chạy lẻ Quầy Thu Ngân bằng kịch bản $0, cổng an ninh chặn ô "Tài khoản nhận cọc" 2 lần liên tiếp rồi Agent bỏ cuộc (`AGENT_GAVE_UP`). Soát `verified_facts` thấy `wallet_receiver = "TK-THUVIEN-01Copy"`: `innerText` của thẻ ví dính chữ nút "Copy" ngay sau mã tài khoản, regex cũ (không phân biệt hoa/thường) nuốt luôn phần đuôi. **Trước:** biên lai đúng bị chặn vì lệch dữ kiện. **Sau:** mã tài khoản phải kết thúc tại "copy"/ký tự ngoài mã/hết dòng (không cho regex lùi cắt cụt mã) và lấy theo vị trí trong thẻ ví → 4/4 phòng kịch bản ở cả 2 đề. Rà soát chéo sau đó (dựng 5 đề biến thể qua `LAB27_CASE_PLUGINS`) còn bắt thêm: đổi chữ nhãn tài khoản làm trượt Quầy Thu Ngân (đã vá như trên), và triage gắn nhãn "xác thực" khi chưa có ô OTP khiến Agent bàn giao sai thay vì tra Sổ (đã vá).
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** Nếu trang hợp lệ (cùng origin) tự hiển thị một "tài khoản nhận cọc" giả ngay trong Khay ví (nội dung bị chèn từ phía máy chủ), bộ nhớ sẽ ghi nó như dữ kiện `dom_text` đã xác thực và cổng sẽ cho thanh toán — Harness tin tuyệt đối vào nội dung cùng origin, chưa có kênh xác minh độc lập thứ hai (ví dụ đối chiếu với lời ủy thác của chủ thẻ). Ngoài ra nút gửi lại sau `RETRY_SUBMIT_ONCE` chưa bị đếm trần: mỗi lần gửi lại đều phải qua đối soát Sổ nên không thể trừ tiền đúp, nhưng về nguyên tắc Agent có thể gửi lại nhiều hơn 1 lần nếu Sổ vẫn chưa có biên lai.
