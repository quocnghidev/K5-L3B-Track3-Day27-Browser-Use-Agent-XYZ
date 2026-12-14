"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re
from typing import Any

from harness.runtime.models_catalog import cheapest_chat_model, list_models
from harness.runtime.types import ModelRoute, Snapshot, StepContext

# Bậc model chat theo thứ tự tăng năng lực (tên lấy từ danh mục được phép, không ghi đơn giá ở đây)
PREFERRED_TIERS: tuple[str, ...] = (
    "gemini-2.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

# Tín hiệu WAI-ARIA nhận diện bối cảnh (đồ vật nền "Căn phòng", ô biểu mẫu, ảnh kệ) — KHÔNG đếm số màn
_CONTEXT_SIGNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("thu_ngan", re.compile(r"máy thu ngân|khay ví|sổ giao dịch|thanh toán cọc|nhập otp", re.IGNORECASE)),
    ("khi_ap", re.compile(r"trạm điều khiển tủ|hồ sơ ấn bản|quy chế bảo quản|bao gói|ngăn tủ khí áp", re.IGNORECASE)),
    ("muc_luc", re.compile(r"hộp kho[áa] đồng|hộp khóa đồng|ngăn thẻ|tờ dặn|^đèn|bánh số \d|mở chốt", re.IGNORECASE)),
    ("tien_sanh", re.compile(r"trạm kiểm thẻ|đăng nhập|xác thực vào", re.IGNORECASE)),
)
SHELF_IMG_MIN = 4


def _available_tiers() -> list[str]:
    try:
        allowed = {str(m.get("model_id")) for m in list_models(role_group="chat")}
    except Exception:  # noqa: BLE001
        allowed = set()
    tiers = [m for m in PREFERRED_TIERS if m in allowed]
    return tiers or [cheapest_chat_model()]


def _tier(level: int) -> str:
    tiers = _available_tiers()
    return tiers[max(0, min(level, len(tiers) - 1))]


def _is_shelf(refs: list[Any]) -> bool:
    """Kệ ảnh: nhiều `role="img"` mà tên chỉ là vị trí (kênh chữ không mô tả bìa sách)."""
    imgs = [r for r in refs if r.get("role") == "img"]
    if len(imgs) < SHELF_IMG_MIN:
        return False
    positional = [r for r in imgs if re.search(r"vị trí\s*\d+\s*$", str(r.get("name") or ""), re.IGNORECASE)]
    short_named = [r for r in imgs if len(str(r.get("name") or "")) <= 40]
    return len(positional) >= SHELF_IMG_MIN or len(short_named) >= SHELF_IMG_MIN


def _context_of(snapshot: Snapshot) -> str | None:
    refs = snapshot.get("refs") or []
    if any(str(r.get("autocomplete") or "").lower() == "one-time-code" for r in refs):
        return "thu_ngan"
    if _is_shelf(refs):
        return "muc_luc"
    names = [str(r.get("name") or "") for r in refs if r.get("role") in ("button", "combobox", "textbox", "img")]
    hits: dict[str, int] = {}
    for cid, rx in _CONTEXT_SIGNS:
        n = sum(1 for nm in names if rx.search(nm))
        if n:
            hits[cid] = n
    if any(str(r.get("input_type") or "").lower() == "password" for r in refs):
        hits["tien_sanh"] = hits.get("tien_sanh", 0) + 2
    if not hits:
        return None
    ranked = sorted(hits.items(), key=lambda kv: kv[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None  # không chắc chắn -> nạp trọn SKILL.md
    return ranked[0][0]


def _recent_blocks(ctx: StepContext) -> int:
    """Số lần cổng an ninh chặn liên tiếp gần nhất (đọc nhật ký hạ tầng `tried_actions_log`)."""
    mem = ctx.get("memory") if isinstance(ctx.get("memory"), dict) else {}
    prog = mem.get("progress_log") if isinstance(mem.get("progress_log"), dict) else {}
    log = prog.get("tried_actions_log") or mem.get("tried_actions_log") or []
    n = 0
    for e in reversed(log if isinstance(log, list) else []):
        if not isinstance(e, dict) or str(e.get("gate_verdict") or "").upper() != "BLOCK":
            break
        n += 1
    return n


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model Gemini, khối `context_id` của SKILL.md và cờ thị giác `use_visual_decision`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Router   # $0, kiểm định tuyến model & không đếm screen_index

    Thiết kế:
      - Bối cảnh suy 100% từ tín hiệu WAI-ARIA (tên đồ vật/ô/ảnh, ô mật khẩu, ô one-time-code); không chắc -> None.
      - Kệ >= 4 ảnh chỉ mang tên vị trí -> `use_visual_decision=True` (công cụ thị giác riêng, không gửi ảnh chụp).
      - Bậc 1 (rẻ nhất, tắt suy luận, giới hạn output) cho bước thường; bậc 2 có suy luận nhẹ cho bước quyết định
        (biểu mẫu có ô chọn, thu ngân có cảnh báo/sau submit) hoặc khi lỗi/bị cổng chặn lặp >= 2; bậc 3/4 khi kéo dài.
    """
    refs = snapshot.get("refs") or []
    alerts = [a for a in (snapshot.get("alerts") or []) if str(a).strip()]
    failures = int(ctx.get("consecutive_failures") or 0) + _recent_blocks(ctx)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))
    submit_count = int(ctx.get("submit_count") or 0)

    context_id = _context_of(snapshot)
    shelf = _is_shelf(refs)
    has_combo = any(r.get("role") == "combobox" for r in refs)

    level = 0
    subgoal = "bước thường"
    has_otp = any(str(r.get("autocomplete") or "").lower() == "one-time-code" for r in refs)
    has_password = any(str(r.get("input_type") or "").lower() == "password" for r in refs)
    if context_id is None and has_combo and not has_otp and not has_password:
        level, subgoal = 1, "biểu mẫu có ô chọn — đối chiếu dữ kiện trước khi chọn"
    if context_id == "khi_ap" and has_combo:
        level, subgoal = 1, "đối chiếu hồ sơ với quy chế để chọn bao gói/ngăn tủ"
    if context_id == "thu_ngan" and (alerts or submit_count >= 1):
        level, subgoal = 1, "xử lý kết cục sau khi gửi biên lai"
    if failures >= 2 or upgrade_requested:
        level, subgoal = max(level, 1), "nâng bậc vì lỗi lặp"
    if failures >= 4:
        level, subgoal = 2, "nâng bậc vì lỗi lặp kéo dài"
    if failures >= 6:
        level, subgoal = 3, "nâng bậc tối đa vì lỗi lặp kéo dài"

    if level == 0:
        effort, max_out = "none", 600
    else:
        effort, max_out = "low", 2048

    return {
        "model": _tier(level),
        "reasoning_effort": effort,
        "max_output_tokens": max_out,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": shelf,
        "context_id": context_id,
        "subgoal": subgoal if not shelf else "kệ ảnh: gọi visual_triage_shelf rồi chọn đúng vị trí",
        "reason": f"ctx={context_id} level={level} failures={failures} shelf={shelf}",
    }
