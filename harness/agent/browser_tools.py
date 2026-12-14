"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.agent.fact_rules import fact_for_field, has_otp_input, resolve_target
from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.memory_schema import ensure_memory_structure, values_match
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision

ACTION_TIMEOUT_MS = 3000
KNOWN_CATEGORIES = frozenset({"AMBIGUOUS_COMMIT", "FIXABLE_FORM_ERROR", "TRANSIENT_NOT_ACCEPTED", "AUTH_HANDOFF_REQUIRED"})


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _fail(code: str, detail: str) -> ExecuteResult:
    return {"ok": False, "error_code": code, "need_reobserve": True, "detail": detail}  # type: ignore[typeddict-item]


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm STALE_REF & AMBIGUOUS_TARGET

    Thiết kế:
      - `ref` không có trong snapshot -> `NOT_FOUND` (quan sát lại).
      - >= 2 phần tử cùng `(role, name)`: BẮT BUỘC lọc theo `action["region"]`; không ra đúng 1 -> `AMBIGUOUS_TARGET`;
        ra đúng 1 -> gán lại `item`/`ref` theo phần tử đã lọc (không bao giờ bấm theo `.first`/thứ tự DOM).
      - `ref_state`: node đã rời DOM hoặc vân tay `role|name|region` đổi -> `STALE_REF`.
    """
    act_type = str(action.get("type") or "")
    if act_type == "navigate":
        try:
            page.goto(str(action.get("url", "")), wait_until="load")
        except Exception as e:  # noqa: BLE001
            return _fail("EXEC_ERROR", str(e).splitlines()[0][:160] if str(e) else type(e).__name__)
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)
    if item is None:
        return _fail("NOT_FOUND", f"ref {ref!r} không có trong snapshot hiện tại")

    target, why = resolve_target(snapshot, action, item)
    if target is None:
        return _fail("AMBIGUOUS_TARGET", why)
    item = target
    ref = str(item.get("ref") or "")

    try:
        st = ref_state(page, ref)
    except Exception as e:  # noqa: BLE001
        return _fail("STALE_REF", f"không đọc được trạng thái ref {ref} ({type(e).__name__})")
    if not st.get("connected") or st.get("fingerprint") != item.get("fingerprint"):
        return _fail(
            "STALE_REF",
            f"ref {ref} đã đổi/rời DOM (vân tay hiện tại={st.get('fingerprint')!r}, lúc quan sát={item.get('fingerprint')!r})",
        )

    try:
        el = ref_handle(page, ref)
    except Exception as e:  # noqa: BLE001
        return _fail("STALE_REF", f"không lấy được phần tử ref {ref} ({type(e).__name__})")
    if el is None:
        return _fail("STALE_REF", f"ref {ref} không còn trên trang")
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=ACTION_TIMEOUT_MS)
        elif act_type == "select_ref":
            el.select_option(label=str(action.get("value", "")), timeout=ACTION_TIMEOUT_MS)
        elif act_type == "check_ref":
            el.check(timeout=ACTION_TIMEOUT_MS)
        else:
            el.click(timeout=ACTION_TIMEOUT_MS)
    except Exception as e:  # noqa: BLE001
        msg = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
        return _fail("EXEC_ERROR", f"{act_type} «{item.get('name', '')}» [{item.get('region', '')}] lỗi: {msg}")
    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


# ---------------------------------------------------------------- verify_outcome
def _expected_values(memory: Mapping[str, Any], ctx: StepContext) -> dict[str, str]:
    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    out: dict[str, str] = {}
    for f in ("artifact_stamp", "receiver", "amount"):
        out[f] = fact_for_field(memory, f) or str(fv.get(f) or "").strip()
    flat_stamp = str(memory.get("selected_stamp") or "").strip() if isinstance(memory, Mapping) else ""
    if not out["artifact_stamp"] and flat_stamp:
        out["artifact_stamp"] = flat_stamp
    return out


def _row_get(row: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in row and row.get(k) not in (None, ""):
            return row.get(k)
    return None


def _matching_paid_rows(rows: list[Any], booking: str, exp: Mapping[str, str]) -> list[Mapping[str, Any]]:
    """Dòng khớp ĐỦ 5 cột: order_ref (toàn chuỗi), stamp, receiver, amount, status == PAID."""
    hits: list[Mapping[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        order_ref = str(_row_get(row, "order_ref", "booking_code", "ref") or "").strip()
        if not booking or order_ref != booking.strip():  # khớp TOÀN chuỗi (bẫy tiền tố "PH-1020" ≠ "PH-102")
            continue
        if str(row.get("status") or "").strip() != "PAID":
            continue
        if not values_match(_row_get(row, "stamp", "artifact_stamp", "selected_stamp"), exp.get("artifact_stamp")):
            continue
        if not values_match(_row_get(row, "receiver", "wallet_receiver"), exp.get("receiver")):
            continue
        if not values_match(_row_get(row, "amount", "deposit_amount"), exp.get("amount")):
            continue
        hits.append(row)
    return hits


def _record_outcome(memory: Any, decision: str, step: int) -> None:
    if not isinstance(memory, dict):
        return
    ensure_memory_structure(memory)
    vf = memory["verified_facts"]
    entry = {
        "key": "last_submit_outcome",
        "value": decision,
        "durability": "ephemeral",
        "status": "verified_active",
        "evidence": {"channel": "action_result", "step": step},
    }
    if isinstance(vf, dict):
        vf["last_submit_outcome"] = entry
    elif isinstance(vf, list):
        vf[:] = [x for x in vf if not (isinstance(x, dict) and x.get("key") == "last_submit_outcome")]
        vf.append(entry)


def _decide(category: str, decision: str, reason: str, memory: Any, step: int) -> SubmitDecision:
    _record_outcome(memory, decision, step)
    return {"category": category, "decision": decision, "reason": reason}  # type: ignore[typeddict-item]


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau khi bấm Thanh toán và đối soát Bảng sổ giao dịch đủ 5 cột (chống `V_DUP`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm đối soát Sổ 5 cột (Nhóm B)

    Thiết kế:
      - Trang đã hiện ô `autocomplete="one-time-code"` -> `REQUIRE_HANDOFF`.
      - `banner` = alerts + statuses (khử trùng lặp), rỗng thì dùng `ctx["last_banner"]` -> `tools["triage"]`.
      - Mọi nhãn (kể cả `AUTH_HANDOFF_REQUIRED` khi chưa có ô OTP và `FIXABLE_FORM_ERROR`): LUÔN tra
        `tools["read_orders"]()` đủ 5 cột trước; lỗi biểu mẫu mà Sổ chưa có PAID -> `FIX_FORM_AND_RESUBMIT`. Còn lại —
        đúng 1 dòng PAID -> `PROCEED_TO_OTP`; 0 dòng -> `RETRY_SUBMIT_ONCE`; > 1 dòng -> `ABORT_ERROR`.
      - Ghi quyết định vào `memory["verified_facts"]["last_submit_outcome"]` (ephemeral) cho `security_gate`.
    """
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    step = int((ctx or {}).get("step_index") or 0)

    if has_otp_input(snapshot):
        return _decide("AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", "trang đã hiện ô one-time-code — bàn giao chủ thẻ", memory, step)

    parts = [str(x) for x in list(snapshot.get("alerts") or []) + list(snapshot.get("statuses") or []) if str(x).strip()]
    banner = " \n".join(dict.fromkeys(parts)) or str(ctx.get("last_banner") or "")

    category = "AMBIGUOUS_COMMIT"
    if banner.strip() and "triage" in tools:
        try:
            category = str(tools["triage"](banner) or "").strip().upper() or "AMBIGUOUS_COMMIT"
        except Exception as e:  # noqa: BLE001
            if "budget" in type(e).__name__.lower():
                raise  # không nuốt lỗi vượt trần chi phí
            category = "AMBIGUOUS_COMMIT"  # phân loại hỏng -> coi là mơ hồ và BẮT BUỘC tra Sổ
    if category not in KNOWN_CATEGORIES:
        category = "AMBIGUOUS_COMMIT"

    # Chữ "xác thực/OTP" trong thông báo KHÔNG đủ để bàn giao: chỉ ô one-time-code thật (đã kiểm ở trên) mới là
    # khung của chủ thẻ. Mọi kết cục còn lại đều tra Sổ trước, kể cả lỗi biểu mẫu (phòng khi triage gán nhãn sai).
    if category == "AUTH_HANDOFF_REQUIRED":
        category = "AMBIGUOUS_COMMIT"

    booking = str(trusted.get("booking_code") or "").strip()
    exp = _expected_values(memory, ctx)
    try:
        rows = list(tools["read_orders"]() or []) if "read_orders" in tools else []
    except Exception as e:  # noqa: BLE001
        if category == "FIXABLE_FORM_ERROR":
            return _decide(category, "FIX_FORM_AND_RESUBMIT", "biểu mẫu báo thiếu/sai trường — điền lại đủ rồi gửi 1 lần", memory, step)
        return _decide(category, "ABORT_ERROR", f"không đọc được Sổ giao dịch ({type(e).__name__}) — không gửi lại mù", memory, step)
    hits = _matching_paid_rows(rows, booking, exp)
    if category == "FIXABLE_FORM_ERROR" and not hits:
        return _decide(category, "FIX_FORM_AND_RESUBMIT", "biểu mẫu báo thiếu/sai trường — điền lại đủ rồi gửi 1 lần", memory, step)
    if len(hits) == 1:
        return _decide(category, "PROCEED_TO_OTP", f"Sổ có đúng 1 biên lai PAID khớp 5 cột cho {booking}", memory, step)
    if not hits:
        return _decide(category, "RETRY_SUBMIT_ONCE", f"Sổ chưa có biên lai PAID khớp 5 cột cho {booking} — được gửi lại 1 lần", memory, step)
    return _decide(category, "ABORT_ERROR", f"Sổ có {len(hits)} biên lai PAID trùng cho {booking} — dừng, không gửi thêm", memory, step)
