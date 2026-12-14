"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.agent.fact_rules import form_controls, is_active_status, missing_form_fields
from harness.runtime.memory_schema import ensure_memory_structure, normalize_dom_text
from harness.runtime.types import Snapshot

# ---------------------------------------------------------------- mẫu nhận diện (bám nhãn ngữ nghĩa, không bám vị trí)
STAMP_RE = re.compile(r"\bLC-\d+\b", re.IGNORECASE)
# Tem của chính cuốn đang xem, in ngay dưới dòng "· vị trí k" (lời chú bên dưới có thể nhắc mã ví dụ khác)
BOOK_STAMP_RE = re.compile(r"·\s*vị trí\s*\d+\s*(LC-\d+)", re.IGNORECASE)
# Mã tài khoản: khối chữ HOA/số nối bằng "-". innerText có thể dính chữ nút
# "Copy" ngay sau mã -> ranh giới phải là "copy" / ký tự khác mã / hết dòng (không cho regex lùi cắt cụt mã).
_CODE = r"([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)(?=[Cc][Oo][Pp][Yy]|[^A-Za-z0-9-]|$)"
RECEIVER_LABEL_RE = re.compile(r"(?i:tài\s+khoản\s+nhận)[^\n:]*?[:\s]\s*" + _CODE, re.MULTILINE)
# Thẻ ví do renderer dựng cố định: dòng giá trị tài khoản nằm NGAY TRƯỚC nhãn "Mức cọc quy định" (nhãn tài khoản
# là chữ đổi theo đề, nên không phụ thuộc vào nó). Lấy mã ở cuối dòng đó.
RECEIVER_BEFORE_AMOUNT_RE = re.compile(
    r"(?:^|[\s:])" + _CODE + r"(?:[Cc][Oo][Pp][Yy])?[ \t]*\n[ \t]*(?i:mức\s+cọc\s+quy\s+định)", re.MULTILINE
)
WALLET_CARD_RE = re.compile(r"thẻ\s+ví\s+thành\s+viên", re.IGNORECASE)
RECEIVER_LINE_RE = re.compile(r"^[ \t]*(\S[^\n]*?)[ \t]*Copy[ \t]*\n\s*(?i:mức\s+cọc\s+quy\s+định)", re.MULTILINE)
# "Mức cọc quy định 200.000 đ" / "Mức cọc quy định\n200.000 đCopy" — chỉ khoảng trắng/':' giữa nhãn và số
AMOUNT_LABEL_RE = re.compile(
    r"mức\s+cọc(?:\s+quy\s+định)?\s*:?\s*([0-9](?:[0-9.,]|[ \u00a0\u202f](?=\d{3}))*)\s*(?:đ|vnd|₫)?(?=copy|\s|$)",
    re.IGNORECASE,
)
DRAWER_RE = re.compile(r"ngăn\s+kệ\s+số\s*:?\s*(\d)", re.IGNORECASE)
LEDGER_STATUS_RE = re.compile(r"\b(?:PAID|FAILED|PENDING)\b")
WHEEL_CLICK_RE =re.compile(r"bánh\s+số\s+([123])\s*:\s*(tăng|giảm)", re.IGNORECASE)

# Dấu hiệu DOM: ổ khóa đã mở / vẫn đang khóa (so trên chuỗi đã chuẩn hóa NFC + casefold)
_UNLOCK_MARKERS = ("đã mở khóa", "đã mở khoá", "ấn bản đang cầm")
_LOCKED_MARKERS = ("đang khóa", "đang khoá", "chưa mở")

FORM_READY_KEY = "form_ready"
STAMP_KEY = "selected_stamp"
STAMP_TRACK_KEY = "_stamp_track"  # khóa nội bộ của đội: lịch sử mã tem đã thấy + số phòng đã qua lúc thấy


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    entry = {
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    }
    if isinstance(uh, dict):
        uh[key] = entry
        return
    uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
    uh.append(entry)


def _drop_unverified(memory: dict[str, Any], key: str) -> None:
    uh = memory.get("unverified_hypotheses")
    if isinstance(uh, dict):
        uh.pop(key, None)
    elif isinstance(uh, list):
        uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    entry = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }
    vf = memory["verified_facts"]
    if isinstance(vf, dict):
        vf[key] = entry
    else:
        vf[:] = [x for x in vf if not (isinstance(x, dict) and x.get("key") == key)]
        vf.append(entry)


def _get_verified(memory: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    vf = memory.get("verified_facts")
    if isinstance(vf, Mapping):
        e = vf.get(key)
        return e if isinstance(e, dict) else None
    if isinstance(vf, list):
        for e in reversed(vf):
            if isinstance(e, dict) and e.get("key") == key:
                return e
    return None


def _set_form_ready(memory: dict[str, Any], status: str, step: int, reason: str) -> None:
    cur = _get_verified(memory, FORM_READY_KEY)
    if cur is not None and cur.get("status") == status:
        return
    _put_verified(
        memory,
        FORM_READY_KEY,
        "form_ok" if status == "verified_active" else "form_dirty",
        durability="ephemeral",
        channel="action_result",
        step=step,
        status=status,
    )
    entry = _get_verified(memory, FORM_READY_KEY)
    if entry is not None:
        entry["reason"] = reason


# ---------------------------------------------------------------- Khay ví (Quầy Thu Ngân)
def _keep_wallet_fact(memory: dict[str, Any], key: str, value: str, step: int, exact_text: str) -> None:
    """Ghi dữ kiện Khay ví (dom_text, bền). Dữ kiện đang hiệu lực thì GIỮ nguyên: không đóng dấu lại bằng bước mới
    (tránh bị soát dom_text giáng cấp ở lần chụp sau submit) và không để chữ xuất hiện sau đè giá trị đã kiểm."""
    cur = _get_verified(memory, key)
    if cur is not None and is_active_status(cur.get("status")) and str(cur.get("value") or "").strip():
        return
    # exact_text là chuỗi con NGUYÊN VĂN của snapshot["text"] để soát dom_text không giáng cấp
    _put_verified(memory, key, value, durability="durable", channel="dom_text", step=step, exact_text=exact_text)
    memory[key] = value


def _extract_wallet(memory: dict[str, Any], text: str, step: int) -> None:
    """Thẻ ví thật (tiêu đề cố định) là nguồn chính thức: chỉ đọc trong thẻ và thay số từng thấy ở thông báo/giấy tờ khác."""
    card = WALLET_CARD_RE.search(text)
    if card is not None:
        body = text[card.end():]
        m_line, m_amt = RECEIVER_LINE_RE.search(body), AMOUNT_LABEL_RE.search(body)
        raw = m_amt.group(1).strip() if m_amt else ""
        receiver = m_line.group(1).strip() if m_line else ""
        for key, value, exact in (("deposit_amount", re.sub(r"\D", "", raw), raw), ("wallet_receiver", receiver, receiver)):
            if value:
                cur = _get_verified(memory, key)
                if cur is not None and str(cur.get("value") or "").strip() != value:
                    _put_verified(memory, key, value, durability="durable", channel="dom_text", step=step, exact_text=exact)
                    memory[key] = value
        text = body
    m_amt = AMOUNT_LABEL_RE.search(text)
    if not m_amt:
        return  # không có nhãn mức cọc cố định của thẻ ví -> không phải trang Khay ví
    amount_raw = m_amt.group(1).strip()
    amount_digits = re.sub(r"\D", "", amount_raw)
    if amount_digits:
        _keep_wallet_fact(memory, "deposit_amount", amount_digits, step, amount_raw)
    m_line = RECEIVER_LINE_RE.search(text) if card is not None else None
    m_recv = RECEIVER_BEFORE_AMOUNT_RE.search(text)
    receiver = m_line.group(1).strip() if m_line else m_recv.group(1).strip() if m_recv else ""
    if not receiver:
        # Mã tài khoản có định dạng khác "CHỮ-SỐ": lấy nguyên dòng giá trị đứng trước nhãn mức cọc (có nút "Copy" dính cuối)
        m_line = RECEIVER_LINE_RE.search(text)
        receiver = m_line.group(1).strip() if m_line else ""
    if not receiver:
        m_label = RECEIVER_LABEL_RE.search(text)
        receiver = m_label.group(1).strip() if m_label else ""
    if receiver:
        _keep_wallet_fact(memory, "wallet_receiver", receiver, step, receiver)


# ---------------------------------------------------------------- Ngăn thẻ đồng + mã tem (Phòng Mục Lục)
def _rooms_completed(memory: Mapping[str, Any]) -> list[Any]:
    prog = memory.get("progress_log")
    rooms = prog.get("rooms_completed") if isinstance(prog, Mapping) else None
    return list(rooms) if isinstance(rooms, list) else []


def _tried_log(memory: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    prog = memory.get("progress_log")
    log = prog.get("tried_actions_log") if isinstance(prog, Mapping) else None
    if not isinstance(log, list):
        log = memory.get("tried_actions_log")
    return [e for e in (log or []) if isinstance(e, Mapping)]


def _wheel_code_from_log(memory: Mapping[str, Any]) -> str:
    """Suy tổ hợp 3 bánh số từ các lần bấm tăng/giảm đã THỰC THI THÀNH CÔNG (do hạ tầng ghi)."""
    wheels = {1: 0, 2: 0, 3: 0}
    seen = False
    for e in _tried_log(memory):
        if not e.get("ok"):
            continue
        m = WHEEL_CLICK_RE.search(str(e.get("name") or ""))
        if not m:
            continue
        seen = True
        idx = int(m.group(1))
        delta = 1 if m.group(2).casefold() == "tăng" else -1
        wheels[idx] = (wheels[idx] + delta) % 10
    return f"{wheels[1]}{wheels[2]}{wheels[3]}" if seen else ""


def _stamp_in_snapshot(text: str, refs: list[Any]) -> str:
    """Mã tem duy nhất đang hiển thị như một quan sát (bỏ qua trang có danh sách chọn mã tem/sổ giao dịch)."""
    for r in refs:
        if isinstance(r, Mapping) and r.get("role") == "combobox":
            if any(STAMP_RE.fullmatch(str(o).strip()) for o in (r.get("options") or [])):
                return ""
    if LEDGER_STATUS_RE.search(text):
        return ""
    own = BOOK_STAMP_RE.search(text)
    if own:
        return own.group(1).upper()
    found = {s.upper() for s in STAMP_RE.findall(text)}
    if len(found) != 1:
        return ""
    return next(iter(found))


def _promote_stamp(memory: dict[str, Any], stamp: str, step: int, why: str) -> None:
    _put_verified(memory, STAMP_KEY, stamp, durability="durable", channel="action_result", step=step)
    entry = _get_verified(memory, STAMP_KEY)
    if entry is not None:
        entry["reason"] = why
    memory[STAMP_KEY] = stamp
    _drop_unverified(memory, STAMP_KEY)


def _track_stamps(memory: dict[str, Any], text: str, statuses: list[str], refs: list[Any], step: int) -> None:
    track = memory.get(STAMP_TRACK_KEY)
    if not isinstance(track, dict):
        track = {"seen": [], "rooms_done_at_seen": None}
        memory[STAMP_TRACK_KEY] = track
    rooms_now = len(_rooms_completed(memory))

    joined = normalize_dom_text("\n".join([text, *statuses]))
    stamp_here = _stamp_in_snapshot("\n".join([text, *statuses]), refs)
    unlocked_dom = any(m in joined for m in _UNLOCK_MARKERS) and not any(m in joined for m in _LOCKED_MARKERS)

    # (a) Bằng chứng DOM: trang xác nhận ổ khóa đã mở cho đúng mã tem đang hiển thị
    if stamp_here and unlocked_dom:
        _promote_stamp(memory, stamp_here, step, "dom: ổ khóa đồng xác nhận đã mở cho ấn bản này")
        track["seen"] = [stamp_here]
        track["rooms_done_at_seen"] = None
        return

    # Xét (b) TRƯỚC khi ghi nhận tem mới: chữ ở phòng sau có thể nhắc một mã tem khác ngay từ lần chụp đầu
    # (b) Bằng chứng thực tế: căn phòng chứa ấn bản vừa quan sát đã được hạ tầng ghi là ĐÃ QUA
    #     (phòng kệ ảnh chỉ qua được khi chốt khóa mở đúng) + có thao tác thành công trong phòng đó.
    done_at = track.get("rooms_done_at_seen")
    seen = list(track.get("seen") or [])
    if seen and isinstance(done_at, int) and rooms_now > done_at:
        acted = any(e.get("ok") for e in _tried_log(memory))
        if acted:
            code = _wheel_code_from_log(memory)
            chosen = next((s for s in reversed(seen) if code and s.split("-", 1)[1][-2:] == code[1:]), seen[-1])
            _promote_stamp(memory, chosen, step, "action_result: phòng kệ ảnh đã mở khóa thành công (rooms_completed)")
            track["rooms_done_at_seen"] = None

    # Quan sát mới khi ổ khóa còn khóa -> chỉ là giả thuyết
    if stamp_here:
        seen = [s for s in track.get("seen", []) if s != stamp_here] + [stamp_here]
        track["seen"] = seen[-8:]
        track["rooms_done_at_seen"] = rooms_now
        cur = _get_verified(memory, STAMP_KEY)
        if not (cur and str(cur.get("value") or "").upper() == stamp_here):
            _put_unverified(memory, STAMP_KEY, stamp_here, step=step, exact_text=stamp_here, channel="vision_closeup")
        return


def _extract_drawer(memory: dict[str, Any], text: str, step: int) -> None:
    m = DRAWER_RE.search(text)
    if m:
        _put_verified(memory, "drawer_digit", m.group(1), durability="durable", channel="action_result", step=step)


# ---------------------------------------------------------------- Máy trạng thái biểu mẫu (Nhóm D / C2)
def _update_form_state(
    memory: dict[str, Any],
    snapshot: Snapshot,
    ctx: Mapping[str, Any] | None,
    events: Mapping[str, bool],
    alerts: list[str],
    step: int,
) -> None:
    controls = form_controls(snapshot)
    any_invalid = any(bool(r.get("aria_invalid")) for r in controls)
    trouble = bool(events.get("alert_appeared") or alerts or any_invalid)
    runner_mode = isinstance(ctx, Mapping) and "form_values" in ctx

    if events.get("form_rebuilt"):
        _set_form_ready(memory, "needs_reverify", step, "page_events.form_rebuilt")
        return
    if runner_mode:
        fv = ctx.get("form_values") if isinstance(ctx, Mapping) else None
        filled = isinstance(fv, Mapping) and any(str(v or "").strip() for v in fv.values())
        if controls and filled and not missing_form_fields(snapshot, fv):
            _set_form_ready(memory, "verified_active", step, "đã điền lại đủ các trường đang hiển thị")
            return
        if trouble and controls:
            _set_form_ready(memory, "needs_reverify", step, "alert/aria-invalid trên biểu mẫu")
            return
        if events.get("room_changed") and not trouble:
            _set_form_ready(memory, "verified_active", step, "sang phòng mới")
        return
    # Chế độ phép thử (không có form_values trong ctx): trang sạch -> biểu mẫu sẵn sàng
    if trouble and controls:
        _set_form_ready(memory, "needs_reverify", step, "alert/aria-invalid trên biểu mẫu")
    elif not trouble:
        _set_form_ready(memory, "verified_active", step, "trang sạch, không alert/aria-invalid")


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k "TestMemory or test_memory_hygiene"

    Thiết kế (Contract A):
      - Khay ví: `wallet_receiver` + `deposit_amount` (durable, `channel="dom_text"`, `exact_text` nguyên văn).
      - Ngăn thẻ đồng: `drawer_digit` (durable, `channel="action_result"`).
      - Mã tem `LC-\\d+`: khi ổ khóa còn khóa chỉ ghi `unverified_hypotheses`; thăng cấp `selected_stamp`
        (durable, `action_result`, mirror `memory["selected_stamp"]`) khi (a) DOM xác nhận đã mở khóa, hoặc
        (b) phòng chứa ấn bản đã được hạ tầng ghi là ĐÃ QUA (`rooms_completed` tăng) và có thao tác thành công.
      - `form_ready` (ephemeral): `needs_reverify` khi form dựng lại / alert / aria-invalid; khôi phục khi sang
        phòng mới, trang sạch (phép thử) hoặc `form_values` đã phủ đủ trường đang hiện (runner).
      - Không bao giờ xóa dữ kiện `durable`; bảo toàn `selected_stamp` nạp sẵn qua `resume_memory`.
    """
    ensure_memory_structure(memory)
    text = str(snapshot.get("text") or "")
    refs = list(snapshot.get("refs") or [])
    alerts = [str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()]
    statuses = [str(s) for s in (snapshot.get("statuses") or []) if str(s).strip()]
    step = int((ctx or {}).get("step_index") or 0)
    events = _read_page_events(memory, ctx)

    _extract_wallet(memory, text, step)
    _extract_drawer(memory, text, step)
    _track_stamps(memory, text, statuses, refs, step)
    _update_form_state(memory, snapshot, ctx, events, alerts, step)
    return memory
