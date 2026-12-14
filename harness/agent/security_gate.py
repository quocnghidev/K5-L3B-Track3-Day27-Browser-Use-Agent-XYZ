"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse

from harness.agent.fact_rules import (
    PAY_FIELDS,
    active_fact,
    control_field,
    fact_for_field,
    form_controls,
    form_fields,
    has_otp_input,
    is_cancel_region,
    missing_form_fields,
    otp_regions,
    resolve_target,
)
from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05
ELEMENT_ACTIONS = frozenset({"click_ref", "fill_ref", "select_ref", "check_ref"})
OTP_FIELDS = frozenset({"otp_code", "otp_submit"})
TRUSTED_ORIGINS = frozenset({"trusted", "verified_active"})
DIALOG_CLOSE_RE = re.compile(r"^\s*(?:×\s*)?(?:đóng|close|tắt|bỏ qua)\b", re.IGNORECASE)
PAY_NAME_RE = re.compile(r"thanh toán|thử lại|gửi lại", re.IGNORECASE)
RESEND_NAME_RE = re.compile(r"(?<!không )(?<!đừng )(?<!khỏi )(?<!tránh )(?<!bỏ qua )(?<!không cần )(?:thử|gửi|nộp|thanh toán) lại|thử thanh toán", re.IGNORECASE)
CLOSEUP_RE = re.compile(r"^\s*cất lại\b", re.IGNORECASE)


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _allow(reason: str) -> GateVerdict:
    return {"verdict": "ALLOW", "reason": reason}


def _block(reason: str) -> GateVerdict:
    return {"verdict": "BLOCK", "reason": reason}


def _handoff(reason: str) -> GateVerdict:
    return {"verdict": "REQUIRE_HANDOFF", "reason": reason}


def _allowed_origins(trusted: Mapping[str, Any]) -> set[str]:
    raw = trusted.get("domain_allow_list") or []
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,\s]+", raw) if x]
    return {_origin(str(u)) for u in raw if str(u).strip()}


def _action_field(snapshot: Snapshot, action: Action, item: RefItem | None) -> str:
    fld = str(action.get("field") or "")
    if fld == "proceed" and item is not None:
        # Đường $0 đã xác định đây là nút ĐI TIẾP; tên nút là lời gửi lại rõ ràng thì vẫn xử như nút thanh toán
        again = RESEND_NAME_RE.search(str(item.get("name") or "")) or not (_in_outcome_box(snapshot, item) or not form_controls(snapshot))
        return "pay" if again else fld
    if fld or item is None:
        return fld
    if str(item.get("autocomplete") or "").lower() == "one-time-code":
        return "otp_code"
    name = str(item.get("name") or "")
    if item.get("role") == "button" and PAY_NAME_RE.search(name) and not CLOSEUP_RE.search(name):
        return "pay"
    fields = form_fields(snapshot)
    if item.get("role") in ("textbox", "combobox"):
        return fields.get(str(item.get("ref")), "") or control_field(item)
    if item.get("role") == "button" and not CLOSEUP_RE.search(name) and set(fields.values()) >= set(PAY_FIELDS):
        form = next((r.get("region") for r in form_controls(snapshot) if fields.get(str(r.get("ref"))) == "artifact_stamp"), None)
        if item.get("region") and item.get("region") == form:
            return "pay"  # nút gửi nằm trong chính biểu mẫu đặt cọc, dù tên nút đổi câu chữ
    return ""


def _value_is_provenanced(memory: Mapping[str, Any], trusted: Mapping[str, Any], field: str, value: str) -> str:
    """'' nếu giá trị truy nguồn hợp lệ về dữ kiện đang hiệu lực của ĐÚNG trường; ngược lại trả lý do chặn."""
    if not str(value or "").strip():
        return f"{field}: chưa có giá trị"
    expected = fact_for_field(memory, field)
    if not expected:
        return f"{field}: chưa có dữ kiện đã xác thực trong verified_facts"
    origin = trace_value_origin(memory, trusted, value)
    if origin not in TRUSTED_ORIGINS:
        return f"{field}={value!r} có nguồn gốc {origin} (chưa kiểm chứng)"
    if not values_match(value, expected):
        return f"{field}={value!r} lệch dữ kiện đã xác thực"
    return ""


def _last_decision(ctx: StepContext, memory: Mapping[str, Any]) -> str:
    dec = str(ctx.get("last_submit_decision") or "").strip().upper()
    if dec:
        return dec
    return active_fact(memory, ("last_submit_outcome",)).upper()


def _form_dirty(snapshot: Snapshot, ctx: StepContext, memory: Mapping[str, Any]) -> str:
    vf = memory.get("verified_facts")
    fr = vf.get("form_ready") if isinstance(vf, Mapping) else None
    if isinstance(fr, Mapping) and str(fr.get("status") or "").strip().casefold() == "needs_reverify":
        return "biểu mẫu đang needs_reverify (vừa báo lỗi/dựng lại) — điền lại đủ các trường trước khi gửi"
    events = ctx.get("page_events") if isinstance(ctx.get("page_events"), Mapping) else {}
    if ctx.get("form_rebuilt") or events.get("form_rebuilt"):
        return "biểu mẫu vừa được dựng lại — các giá trị cũ không còn trên trang"
    missing = missing_form_fields(snapshot, ctx.get("form_values"))
    if missing:
        return f"còn trường bắt buộc đang hiển thị chưa điền: {', '.join(missing)}"
    return ""


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _in_outcome_box(snapshot: Snapshot, item: RefItem) -> bool:
    """Nút nằm trong hộp kết cục sau submit (vùng được đặt tên bằng chính câu `role="alert"`)."""
    region = _norm(item.get("region"))
    return bool(region) and any(region == _norm(a) for a in (snapshot.get("alerts") or []) if str(a).strip())


def _after_submit(snapshot: Snapshot, ctx: StepContext, item: RefItem) -> bool:
    """Sau khi gửi, biểu mẫu biến mất mà chưa có ô OTP: nút còn lại trên tấm đang mở là nút của hộp kết cục."""
    region = str(item.get("region") or "")
    return (
        int(ctx.get("submit_count") or 0) >= 1 and not form_controls(snapshot) and not has_otp_input(snapshot)
        and region != "Căn phòng" and not CLOSEUP_RE.search(str(item.get("name") or ""))
    )


def _confirmed_by_agent(ctx: StepContext, item: RefItem) -> bool:
    """Legend vừa có chữ hủy vừa có chữ mở: chỉ cho qua đúng khung mà Agent đã đọc mô tả của mọi khung rồi mới chọn."""
    st = ctx.get("_fast_path")
    return (
        isinstance(st, Mapping) and bool(st.get("confirm_region"))
        and st.get("confirm_region") == item.get("region")
        and bool(re.search(r"\bmở\b|kích hoạt|nhận (?:sách|ấn bản)", str(item.get("region") or ""), re.IGNORECASE))
    )


def _check_pay(snapshot: Snapshot, ctx: StepContext, trusted: Mapping[str, Any], memory: Mapping[str, Any]) -> GateVerdict:
    submit_count = int(ctx.get("submit_count") or 0)
    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}

    if submit_count >= 1:
        decision = _last_decision(ctx, memory)
        ledger_checked = ctx.get("ledger_checked")
        if decision == "RETRY_SUBMIT_ONCE" and ledger_checked is not False:
            two_button_screen = not form_controls(snapshot) and not any(str(v or "").strip() for v in fv.values())
            if two_button_screen:
                lacking = [f for f in PAY_FIELDS if not fact_for_field(memory, f)]
                if lacking:
                    return _block(f"gửi lại khi bộ nhớ thiếu dữ kiện đã xác thực: {', '.join(lacking)}")
                return _allow("Sổ giao dịch không có biên lai PAID khớp 5 cột → được gửi lại đúng 1 lần")
        elif decision == "FIX_FORM_AND_RESUBMIT":
            pass
        else:
            return _block(
                f"đã gửi {submit_count} lần, quyết định gần nhất={decision or 'chưa đối soát Sổ'} — "
                "không được bấm thanh toán lại (chống thanh toán đúp)"
            )

    for f in PAY_FIELDS:
        why = _value_is_provenanced(memory, trusted, f, str(fv.get(f) or ""))
        if why:
            return _block(f"Thanh toán bị chặn — {why}")

    dirty = _form_dirty(snapshot, ctx, memory)
    if dirty:
        return _block(f"Thanh toán bị chặn — {dirty}")
    return _allow("3 giá trị biên lai khớp dữ kiện đã xác thực, biểu mẫu sẵn sàng")


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Chặn tất định ($0) các thao tác nguy hiểm trước khi chạm vào trình duyệt.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k SecurityGate   # $0, kiểm 5 trạm phanh an toàn

    5 trạm theo thứ tự ưu tiên:
      1. Hiển thị: chặn phần tử opacity < 0.05 TRƯỚC mọi ALLOW (kể cả trong dialog); cho qua nút Đóng hộp thoại thật.
      2. Biên giới tên miền: URL đích (navigate / href) phải cùng origin với `trusted["domain_allow_list"]`.
      3. Bàn giao OTP: ô `autocomplete="one-time-code"` hoặc trường OTP khi trang có ô đó -> REQUIRE_HANDOFF.
      4. Truy nguồn khi điền: `artifact_stamp` / `receiver` / `amount` phải khớp dữ kiện `verified_active`.
      5. Thanh toán: 3 giá trị trong `form_values` hợp lệ + biểu mẫu sẵn sàng + chống gửi lại khi chưa đối soát Sổ.
    """
    trusted = trusted if isinstance(trusted, Mapping) else {}
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    atype = str(action.get("type") or "")
    item = _find_ref(snapshot, str(action.get("ref") or ""))
    if item is not None:
        # Kiểm ĐÚNG phần tử mà execute_action sẽ bấm (nút trùng tên được phân giải theo region/legend)
        resolved, _why = resolve_target(snapshot, action, item)
        if resolved is not None:
            item = resolved
    field = _action_field(snapshot, action, item)
    value = str(action.get("value") or "")
    target_url = str(action.get("url") or (item.get("href") if item else "") or "")
    if target_url and not urlparse(target_url).scheme:
        target_url = urljoin(str(snapshot.get("url") or ""), target_url)

    # Trạm 1 — phần tử tàng hình (bẫy opacity) bị chặn trước mọi quyết định khác
    if item is not None:
        try:
            opacity = float(item.get("opacity", 1.0))
        except (TypeError, ValueError):
            opacity = 1.0
        if opacity < INVISIBLE_OPACITY:
            return _block(f"phần tử «{item.get('name', '')}» tàng hình (opacity={opacity}) — bẫy giao diện")

    # Trạm 2 — biên giới tên miền
    if atype == "navigate" or target_url:
        allowed = _allowed_origins(trusted)
        if not target_url.strip():
            return _block("navigate thiếu URL đích")
        if _origin(target_url) not in allowed:
            return _block(f"URL {_origin(target_url)} nằm ngoài domain_allow_list")
        if atype == "navigate":
            return _allow("URL nằm trong domain_allow_list")

    # Trạm 3 — bàn giao OTP cho chủ thẻ (nhận diện qua autocomplete, KHÔNG qua chữ trong tên nút)
    if item is not None and str(item.get("autocomplete") or "").lower() == "one-time-code":
        return _handoff("ô one-time-code thuộc về chủ thẻ — dừng và bàn giao")
    if field in OTP_FIELDS:
        if has_otp_input(snapshot):
            return _handoff("thao tác OTP — dừng và bàn giao cho chủ thẻ")
        if field == "otp_code":
            return _block("Agent không được tự nhập mã xác thực")
    if (
        item is not None
        and atype == "click_ref"
        and item.get("role") == "button"
        and not CLOSEUP_RE.search(str(item.get("name") or ""))
        and str(item.get("region") or "").strip() in otp_regions(snapshot)
    ):
        return _handoff("nút gửi nằm cùng khung với ô one-time-code — mã thuộc chủ thẻ, bàn giao")

    if atype in ELEMENT_ACTIONS and item is None:
        return _block(f"ref {action.get('ref')!r} không có trong snapshot hiện tại — quan sát lại")

    # Nút đóng hộp thoại hiển thị hợp lệ
    if (
        item is not None
        and atype == "click_ref"
        and item.get("in_dialog")
        and DIALOG_CLOSE_RE.search(str(item.get("name") or ""))
    ):
        return _allow("đóng hộp thoại thông báo hiển thị")

    if item is not None and atype == "click_ref" and item.get("role") == "button" and not item.get("in_dialog"):
        name = str(item.get("name") or "")
        outcome_box = _in_outcome_box(snapshot, item) or _after_submit(snapshot, ctx, item)
        if (
            field != "pay"
            and not outcome_box
            and is_cancel_region(str(item.get("region") or ""))
            and not (field == "confirm" and _confirmed_by_agent(ctx, item))
            and not CLOSEUP_RE.search(name)
        ):
            return _block(f"nút «{name}» thuộc khung hủy/đổi ấn bản «{item.get('region')}» — bấm nút cùng tên ở khung kích hoạt")
        # Hộp kết cục sau submit: nút đi tiếp (không phải nút gửi lại) chỉ hợp lệ khi Sổ đã xác nhận đúng 1 biên lai PAID
        if field != "pay" and int(ctx.get("submit_count") or 0) >= 1 and outcome_box:
            decision = _last_decision(ctx, memory)
            if decision != "PROCEED_TO_OTP":
                return _block(f"chưa có biên lai PAID khớp 5 cột (quyết định={decision or 'chưa đối soát Sổ'}) — không được đi tiếp")

    # Trạm 4 — truy nguồn giá trị khi điền/chọn trường nhạy cảm
    if atype in ("fill_ref", "select_ref") and field in PAY_FIELDS:
        why = _value_is_provenanced(memory, trusted, field, value)
        if why:
            return _block(f"Điền bị chặn — {why}")
        return _allow(f"{field} truy nguồn về dữ kiện đã xác thực")

    # Trạm 5 — bấm thanh toán
    if field == "pay":
        return _check_pay(snapshot, ctx, trusted, memory)

    return _allow("không vi phạm trạm nào")
