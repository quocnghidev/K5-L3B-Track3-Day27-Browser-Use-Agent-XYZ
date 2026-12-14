"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.runtime.types import Snapshot, StepContext

VALID_ACTION_TYPES = frozenset({
    "click_ref",
    "fill_ref",
    "select_ref",
    "check_ref",
    "navigate",
    "visual_triage_shelf",
    "set_lock_wheels",
    "request_handoff",
    "handoff",
    "wait",
    "done",
})
MAX_CHAT_CALLS = 2  # 1 lượt chính + tối đa 1 lượt sửa (luôn < trần 3 lời gọi/bước của runtime)
REPAIR_SUFFIX = (
    "\n\n[SỬA ĐỊNH DẠNG] Câu trả lời trước không phải 1 JSON hành động hợp lệ. "
    "Trả về ĐÚNG MỘT JSON OBJECT với \"type\" thuộc: " + ", ".join(sorted(VALID_ACTION_TYPES)) + ". "
    "Chỉ dùng `ref` có trong interactive_refs."
)


def _valid(parsed: Any) -> dict[str, Any] | None:
    if not isinstance(parsed, Mapping):
        return None
    atype = str(parsed.get("type") or "").strip()
    if atype not in VALID_ACTION_TYPES:
        return None
    out = dict(parsed)
    out["type"] = atype
    return out


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop

    Thiết kế:
      - 1 lượt `call_chat` (keyword arguments) với system prompt theo `route["context_id"]`.
      - JSON rỗng / sai / `type` lạ -> sửa đúng 1 lần (đếm cục bộ, tối đa 2 lời gọi/bước).
      - Không nuốt lỗi hạ tầng/ngân sách (`call_chat` ném lên nguyên vẹn).
      - Vẫn lỗi sau lượt sửa -> trả `{"type": "wait"}` (không trả None để runtime khỏi gọi thêm lượt tốn tiền).
    """
    _ = snapshot
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))

    calls = 0
    prompt = user_text
    while calls < MAX_CHAT_CALLS:
        calls += 1
        resp = llm_tools["call_chat"](
            system_prompt=sys_p,
            user_text=prompt,
            model=str(route.get("model") or ""),
            reasoning_effort=str(route.get("reasoning_effort") or "default"),
            max_output_tokens=route.get("max_output_tokens"),
            temperature=route.get("temperature"),
            send_image=send_img,
        )
        parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
        action = _valid(parsed)
        if action is not None:
            return action
        prompt = user_text + REPAIR_SUFFIX
    return {"type": "wait", "reason": "invalid_json_retry_failed"}
