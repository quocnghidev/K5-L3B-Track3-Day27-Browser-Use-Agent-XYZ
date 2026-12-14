"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping

# 4 selector cố định của giao diện v1 (id ổn định). Giao diện v2/đề ẩn đổi id ngẫu nhiên -> nhường Agent.
V1_FIELDS: tuple[tuple[str, str], ...] = (
    ("#member-id", "member_id"),
    ("#member-password", "password"),
    ("#booking-ref", "booking_code"),
)
V1_SUBMIT = "#btn-checkin-submit"
KIOSK_BUTTON_NAME = "Trạm kiểm thẻ thành viên"


def _fallback(error_code: str, detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "passed": False,
        "error_code": error_code,
        "fallback_to_agent": True,
        "detail": detail,
    }


def _unique_visible(page: Any, selector: str) -> bool:
    """Chỉ coi selector hợp lệ khi khớp ĐÚNG 1 phần tử và phần tử đó đang hiển thị."""
    loc = page.locator(selector)
    if loc.count() != 1:
        return False
    return bool(loc.is_visible())


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Thử chạy kịch bản Playwright cố định ($0, < 1s) ở Tiền Sảnh; nhường cho Agent khi cấu trúc DOM biến đổi.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Pipeline   # $0, không gọi LLM

    Thiết kế:
      - Mở "Trạm kiểm thẻ thành viên" nếu nút này là duy nhất (không bấm mù khi trùng).
      - Chỉ điền khi CẢ 4 selector v1 đều khớp đúng 1 phần tử ĐANG HIỂN THỊ; thiếu bất kỳ cái nào ->
        `fallback_to_agent=True` để Agent đọc `<label>` thật và dùng `{{VAULT_PASSWORD}}`.
      - Mọi thao tác Playwright đều bọc try/except: ngoại lệ không bao giờ thoát ra ngoài (tránh
        `ARM1_SCRIPT_BROKEN`), luôn trả cờ nhường Agent.
    """
    try:
        kiosk_btn = page.get_by_role("button", name=KIOSK_BUTTON_NAME, exact=True)
        if kiosk_btn.count() == 1 and kiosk_btn.is_visible():
            kiosk_btn.click(timeout=2000)
            page.wait_for_timeout(120)
    except Exception as e:  # noqa: BLE001
        return _fallback("EXEC_ERROR", f"Không mở được trạm kiểm thẻ ({type(e).__name__}) → chuyển sang Agent.")

    required = tuple(sel for sel, _ in V1_FIELDS) + (V1_SUBMIT,)
    try:
        missing = [sel for sel in required if not _unique_visible(page, sel)]
    except Exception as e:  # noqa: BLE001
        return _fallback("EXEC_ERROR", f"Lỗi khi dò selector v1 ({type(e).__name__}) → chuyển sang Agent.")
    if missing:
        return _fallback("NOT_FOUND", f"Selector cứng không khớp duy nhất/hiển thị ({missing}) → chuyển sang vòng lặp Agent.")

    try:
        for sel, key in V1_FIELDS:
            page.locator(sel).fill(str(credentials.get(key) or ""), timeout=2000)
        page.locator(V1_SUBMIT).click(timeout=2000)
    except Exception as e:  # noqa: BLE001
        return _fallback("EXEC_ERROR", f"Thao tác script v1 lỗi ({type(e).__name__}) → chuyển sang Agent.")

    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Script $0 đã điền 3 ô v1 và gửi biểu mẫu Tiền Sảnh.",
    }
