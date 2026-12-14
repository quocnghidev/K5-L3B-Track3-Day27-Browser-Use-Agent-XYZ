"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.agent import fast_path
from harness.agent.fact_rules import idle_steps, tried_log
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
MAX_IDLE_STEPS = 10  # đủ để router thử hết các bậc model (ngưỡng 2/4/6), sau đó dừng phòng thay vì đốt tới bước 60
RULE_MAX_OUTPUT = 2048  # gồm cả token suy luận
REPAIR_SUFFIX = (
    "\n\n[SỬA ĐỊNH DẠNG] Câu trả lời trước có `type` không hợp lệ. "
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


def _is_content_error(exc: Exception) -> bool:
    """Model trả JSON hỏng: `call_chat` đã tự thử lại 1 lần rồi ném `LLMContentError` (lớp này không được phép import)."""
    return type(exc).__name__ == "LLMContentError"


def _remember(ctx: StepContext, action: dict[str, Any]) -> dict[str, Any]:
    """Đánh dấu bước vừa quyết để `idle_steps` nhận ra Agent đang đứng yên (router dựa vào đó mà nâng bậc)."""
    ctx["agent_mark"] = {  # type: ignore[typeddict-unknown-key]
        "log_len": len(tried_log(ctx.get("memory"))),
        "type": action.get("type"),
        "idle": idle_steps(ctx),
    }
    return action


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Quyết định 1 hành động: đường $0 trước, hỏi model khi không chắc (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop

    Thiết kế:
      - `fast_path.next_action`: bước suy ra chắc chắn từ ARIA + `verified_facts` không gọi model; riêng phần đối chiếu
        quy chế bảo quản hỏi model bằng 1 prompt ngắn.
      - Không chắc -> 1 lượt `call_chat` với system prompt theo `route["context_id"]`; `type` lạ -> sửa đúng 1 lần.
      - JSON hỏng -> trả `wait`, KHÔNG gọi thêm trong bước (runtime đã gọi 2 lần, vượt 3 lần/bước là mất cả lượt chạy);
        `idle_steps` sẽ khiến router nâng bậc model ở bước sau.
      - Không nuốt lỗi hạ tầng/ngân sách. Không trả None để runtime khỏi gọi thêm lượt tốn tiền.
    """
    def ask(system_prompt: str, text: str, effort: str) -> dict[str, Any] | None:
        try:
            resp = llm_tools["call_chat"](
                system_prompt=system_prompt,
                user_text=text,
                model=str(route.get("model") or ""),
                reasoning_effort=effort,
                max_output_tokens=RULE_MAX_OUTPUT,
                temperature=0.0,
            )
        except Exception as exc:  # noqa: BLE001
            if _is_content_error(exc):
                return None
            raise
        parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
        return dict(parsed) if isinstance(parsed, Mapping) else None

    sure = fast_path.next_action(snapshot, route, ctx, ask)
    if sure is not None:
        return _remember(ctx, sure)

    if idle_steps(ctx) >= MAX_IDLE_STEPS:
        return _remember(ctx, {"type": "done", "reason": f"đứng yên {MAX_IDLE_STEPS} bước liên tiếp dù đã nâng bậc model"})

    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "") + fast_path.full_notes(ctx)
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))

    calls = 0
    prompt = user_text
    while calls < MAX_CHAT_CALLS:
        calls += 1
        try:
            resp = llm_tools["call_chat"](
                system_prompt=sys_p,
                user_text=prompt,
                model=str(route.get("model") or ""),
                reasoning_effort=str(route.get("reasoning_effort") or "default"),
                max_output_tokens=route.get("max_output_tokens"),
                temperature=route.get("temperature"),
                send_image=send_img,
            )
        except Exception as exc:  # noqa: BLE001
            if _is_content_error(exc):
                return _remember(ctx, {"type": "wait", "reason": "model trả JSON hỏng"})
            raise
        parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
        action = _valid(parsed)
        if action is not None:
            return _remember(ctx, action)
        prompt = user_text + REPAIR_SUFFIX
    return _remember(ctx, {"type": "wait", "reason": "invalid_action_retry_failed"})
