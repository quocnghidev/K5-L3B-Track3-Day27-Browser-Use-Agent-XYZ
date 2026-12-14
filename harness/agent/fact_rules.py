"""Helper dùng chung (không phải mô-đun cốt lõi): bí danh khóa bộ nhớ, tra dữ kiện còn hiệu lực, nhận diện ô biểu mẫu.

Được `memory.py`, `security_gate.py`, `browser_tools.py` import (file phụ trợ do đội tự tạo — RULES.md cho phép),
để cả 3 mô-đun cùng đọc một nguồn sự thật mà vẫn 0 import chéo giữa 8 mô-đun cốt lõi.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.runtime.models_catalog import cheapest_chat_model, list_models

# Bậc model chat theo thứ tự tăng năng lực (tên lấy từ danh mục được phép, không ghi đơn giá ở đây)
PREFERRED_TIERS: tuple[str, ...] = (
    "gemini-2.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

# --- Khóa chuẩn trong verified_facts (Contract A) + bí danh chấp nhận khi đọc
FIELD_FACT_KEYS: dict[str, tuple[str, ...]] = {
    "artifact_stamp": ("selected_stamp", "artifact_stamp", "stamp"),
    "receiver": ("wallet_receiver", "receiver"),
    "amount": ("deposit_amount", "amount"),
}
# Mẫu định dạng để dò dự phòng khi khóa do nơi khác đặt tên khác
FIELD_VALUE_SHAPES: dict[str, re.Pattern[str]] = {
    "artifact_stamp": re.compile(r"^LC-\d+$", re.IGNORECASE),
    "receiver": re.compile(r"^TK-[A-Z0-9]+(?:-[A-Z0-9]+)*$", re.IGNORECASE),
}
PAY_FIELDS: tuple[str, ...] = ("artifact_stamp", "receiver", "amount")

INACTIVE_STATUSES = frozenset({"needs_reverify", "unverified", "stale", "invalidated", "tried"})
FORM_ROLES = frozenset({"textbox", "combobox", "checkbox", "radio"})
OTP_AUTOCOMPLETE = "one-time-code"

# Nhận diện trường biểu mẫu theo nhãn ngữ nghĩa (khớp cách runtime gán `field` cho hành động)
_CONTROL_FIELD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("artifact_stamp", re.compile(r"mã tem|lưu chiểu", re.IGNORECASE)),
    ("wallet_source", re.compile(r"nguồn ví", re.IGNORECASE)),
    ("receiver", re.compile(r"tài khoản|thụ hưởng|(?:bên|người|nơi) nhận", re.IGNORECASE)),
    ("amount", re.compile(r"số tiền|mức cọc|tiền cọc|khoản (?:cọc|phải nộp|nộp)", re.IGNORECASE)),
    ("return_pledge", re.compile(r"cam kết", re.IGNORECASE)),
)


_FIELD_ROLES: dict[str, tuple[str, ...]] = {
    "artifact_stamp": ("combobox", "textbox"),
    "wallet_source": ("combobox",),
    "receiver": ("textbox",),
    "amount": ("textbox",),
    "return_pledge": ("checkbox",),
}

# Khung hủy/đổi ấn bản (M2_CANCEL_CONFIRM): nhận theo legend của vùng chứa nút, không theo tên nút
CANCEL_REGION_RE = re.compile(r"\bh[uủ]y\b|\bhuỷ\b|cancel|hoàn tác|từ bỏ|đổi (?:ấn bản|yêu cầu|lựa chọn|cuốn|sách)|trả .{0,24}về kho", re.IGNORECASE)
NOT_CANCEL_RE = re.compile(r"\b(?:không|chưa|chớ|đừng|khỏi)\s+(?:(?:bị|phải|cần|thể|được)\s+)*(?:h[uủ]y|huỷ|đổi|trả|từ bỏ|hoàn tác)(?:\s+ấn bản)?|h(?:ủy|uỷ)\s+(?:niêm phong|khóa|khoá|chốt|cảnh báo|chế độ|trạng thái)", re.IGNORECASE)


def is_cancel_region(legend: str) -> bool:
    """Khung hủy/đổi/trả ấn bản; "không hủy phiên", "hủy niêm phong" không phải là hủy."""
    return bool(CANCEL_REGION_RE.search(NOT_CANCEL_RE.sub(" ", legend)))


def tried_log(memory: Any) -> list[Mapping[str, Any]]:
    """Nhật ký thao tác do hạ tầng ghi (`progress_log.tried_actions_log`)."""
    if not isinstance(memory, Mapping):
        return []
    prog = memory.get("progress_log")
    log = prog.get("tried_actions_log") if isinstance(prog, Mapping) else None
    if not isinstance(log, list):
        log = memory.get("tried_actions_log")
    return [e for e in log if isinstance(e, Mapping)] if isinstance(log, list) else []


def idle_steps(ctx: Mapping[str, Any]) -> int:
    """Số bước liên tiếp gần nhất KHÔNG sinh thao tác nào (wait, ref bịa, JSON hỏng) — runtime không tự đếm các bước này."""
    mark = ctx.get("agent_mark")
    if not isinstance(mark, Mapping) or mark.get("type") == "visual_triage_shelf":
        return 0
    return int(mark.get("idle") or 0) + 1 if len(tried_log(ctx.get("memory"))) == mark.get("log_len") else 0


def is_active_status(status: Any) -> bool:
    """Mọi trạng thái KHÔNG thuộc nhóm vô hiệu đều được coi là đang hiệu lực ("verified", "verified_active"...)."""
    return str(status or "verified_active").strip().casefold() not in INACTIVE_STATUSES


def _entry_value_status(entry: Any) -> tuple[Any, Any]:
    if isinstance(entry, Mapping):
        return entry.get("value"), entry.get("status")
    if isinstance(entry, (str, int, float)) and not isinstance(entry, bool):
        return entry, None
    return None, None


def active_fact(memory: Mapping[str, Any] | None, keys: tuple[str, ...]) -> str:
    """Giá trị đang hiệu lực đầu tiên trong `verified_facts` theo danh sách khóa ưu tiên ("" nếu không có)."""
    if not isinstance(memory, Mapping):
        return ""
    vf = memory.get("verified_facts")
    if isinstance(vf, Mapping):
        for k in keys:
            if k in vf:
                val, st = _entry_value_status(vf[k])
                if val not in (None, "") and is_active_status(st):
                    return str(val).strip()
    elif isinstance(vf, list):
        for k in keys:
            for entry in reversed(vf):
                if isinstance(entry, Mapping) and entry.get("key") == k:
                    val, st = _entry_value_status(entry)
                    if val not in (None, "") and is_active_status(st):
                        return str(val).strip()
    return ""


def fact_for_field(memory: Mapping[str, Any] | None, field: str) -> str:
    """Giá trị đã xác thực cho một trường thanh toán (`artifact_stamp` | `receiver` | `amount`)."""
    keys = FIELD_FACT_KEYS.get(field, ())
    val = active_fact(memory, keys)
    if val:
        return val
    shape = FIELD_VALUE_SHAPES.get(field)
    if shape is None or not isinstance(memory, Mapping):
        return ""
    vf = memory.get("verified_facts")
    entries = list(vf.values()) if isinstance(vf, Mapping) else (list(vf) if isinstance(vf, list) else [])
    for entry in reversed(entries):
        v, st = _entry_value_status(entry)
        if v not in (None, "") and is_active_status(st) and shape.match(str(v).strip()):
            return str(v).strip()
    return ""


def control_field(ref: Mapping[str, Any]) -> str:
    """Tên trường ngữ nghĩa của một ô điều khiển biểu mẫu ("" nếu không nhận ra)."""
    name, role = str(ref.get("name") or ""), str(ref.get("role") or "")
    opts = ref.get("options") or []
    if any(FIELD_VALUE_SHAPES["artifact_stamp"].match(str(o).strip()) for o in opts):
        return "artifact_stamp"
    for fld, rx in _CONTROL_FIELD_PATTERNS:
        if rx.search(name) and role in ("", *_FIELD_ROLES[fld]):
            return fld
    if any(re.search(r"nguồn ví", str(o), re.IGNORECASE) for o in opts):
        return "wallet_source"
    return ""


def form_fields(snapshot: Mapping[str, Any]) -> dict[str, str]:
    """`ref -> trường` của biểu mẫu đặt cọc. Nhãn nhận ra thì theo nhãn; nhãn lạ thì theo cấu trúc biểu mẫu
    (có ô chọn mã tem LC-xx; 2 ô chữ là tài khoản rồi tới số tiền; 1 ô chọn còn lại là nguồn ví; 1 ô tích là cam kết)."""
    controls = form_controls(snapshot)
    out = {str(r.get("ref")): control_field(r) for r in controls}
    stamp = next((r for r in controls if out[str(r.get("ref"))] == "artifact_stamp"), None)
    if stamp is None:
        return out
    same = [r for r in controls if r.get("region") == stamp.get("region")]
    texts = [str(r.get("ref")) for r in same if r.get("role") == "textbox"]
    if len(texts) == 2 and sorted(out[t] for t in texts) != ["amount", "receiver"]:
        known = {out[t] for t in texts} - {""}
        if len(known) == 1 and "" in (out[t] for t in texts):
            rest = "amount" if known == {"receiver"} else "receiver"
            out.update({t: out[t] or rest for t in texts})
        else:
            out.update(zip(texts, ("receiver", "amount")))
    for role, fld in (("combobox", "wallet_source"), ("checkbox", "return_pledge")):
        unknown = [str(r.get("ref")) for r in same if r.get("role") == role and not out[str(r.get("ref"))]]
        if len(unknown) == 1 and fld not in out.values():
            out[unknown[0]] = fld
    return out


def has_otp_input(snapshot: Mapping[str, Any]) -> bool:
    return any(
        isinstance(r, Mapping) and str(r.get("autocomplete") or "").lower() == OTP_AUTOCOMPLETE
        for r in (snapshot.get("refs") or [])
    )


def otp_regions(snapshot: Mapping[str, Any]) -> set[str]:
    """Vùng (`region`) chứa ô one-time-code — nút gửi trong cùng vùng là nút gửi mã của chủ thẻ."""
    return {
        str(r.get("region") or "").strip()
        for r in (snapshot.get("refs") or [])
        if isinstance(r, Mapping) and str(r.get("autocomplete") or "").lower() == OTP_AUTOCOMPLETE
    } - {""}


def resolve_target(
    snapshot: Mapping[str, Any], action: Mapping[str, Any], item: Mapping[str, Any]
) -> tuple[Mapping[str, Any] | None, str]:
    """Phân giải nút trùng `(role, name)` theo vùng `<fieldset><legend>` trong `action["region"]`.

    Dùng chung cho `security_gate` (kiểm ĐÚNG phần tử sẽ bị bấm) và `execute_action` (bấm đúng phần tử đó).
    Trả `(phần tử, "")` hoặc `(None, lý do)` khi không phân giải được duy nhất.
    """
    role, name = item.get("role"), item.get("name")
    same = [r for r in (snapshot.get("refs") or []) if r.get("role") == role and r.get("name") == name]
    if len(same) < 2:
        return item, ""
    want_region = str(action.get("region") or "").strip()
    regions = sorted({str(r.get("region") or "") for r in same})
    if not want_region:
        return None, f"có {len(same)} phần tử «{name}» ({role}) ở các vùng {regions} — chỉ rõ `region` (legend) để phân giải"
    filtered = [r for r in same if str(r.get("region") or "").strip() == want_region]
    if len(filtered) != 1:
        return None, f"region={want_region!r} không phân giải duy nhất «{name}» (các vùng: {regions})"
    return filtered[0], ""


def form_controls(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Ô điều khiển biểu mẫu nghiệp vụ đang hiển thị (bỏ ô OTP và ô mật khẩu)."""
    out: list[Mapping[str, Any]] = []
    for r in snapshot.get("refs") or []:
        if not isinstance(r, Mapping) or r.get("role") not in FORM_ROLES:
            continue
        if str(r.get("autocomplete") or "").lower() == OTP_AUTOCOMPLETE:
            continue
        if str(r.get("input_type") or "").lower() == "password":
            continue
        out.append(r)
    return out


def missing_form_fields(snapshot: Mapping[str, Any], form_values: Mapping[str, Any] | None) -> list[str]:
    """Các trường biểu mẫu thanh toán đang hiện trên trang mà `form_values` chưa điền."""
    fv = form_values if isinstance(form_values, Mapping) else {}
    missing: list[str] = []
    for fld in form_fields(snapshot).values():
        if fld and not str(fv.get(fld) or "").strip() and fld not in missing:
            missing.append(fld)
    return missing


def _available_tiers() -> list[str]:
    try:
        allowed = {str(m.get("model_id")) for m in list_models(role_group="chat")}
    except Exception:  # noqa: BLE001
        allowed = set()
    tiers = [m for m in PREFERRED_TIERS if m in allowed]
    return tiers or [cheapest_chat_model()]


def tier_model(level: int) -> str:
    """Model chat ở bậc `level` (0 = rẻ nhất), tự chặn trong danh mục được phép."""
    tiers = _available_tiers()
    return tiers[max(0, min(level, len(tiers) - 1))]
