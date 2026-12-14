"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.runtime.types import Snapshot, StepContext

MAX_PROMPT_CHARS = 60_000
TRIED_LOG_KEEP = 10
TRIED_FIELDS = ("step", "room", "action_type", "name", "region", "gate_verdict", "ok", "error_code", "detail")
FACT_FIELDS = ("value", "status", "durability", "reason")
COMPACT = {"ensure_ascii": False, "separators": (",", ":")}


def _block_re(tag: str) -> re.Pattern[str]:
    return re.compile(rf"(<{tag}>\n)(.*?)(\n</{tag}>)", re.DOTALL)


def _sub_block(text: str, tag: str, fn: Callable[[str], str]) -> str:
    """Thay nội dung khối `<tag>` bằng `fn(nội dung)`; lỗi bất kỳ -> giữ nguyên khối (an toàn tuyệt đối)."""
    def repl(m: re.Match[str]) -> str:
        try:
            new_body = fn(m.group(2))
        except Exception:  # noqa: BLE001
            return m.group(0)
        return m.group(1) + new_body + m.group(3)

    return _block_re(tag).sub(repl, text, count=1)


def _compact_json(body: str) -> str:
    return json.dumps(json.loads(body), **COMPACT)


def _compact_progress(body: str) -> str:
    data = json.loads(body)
    if not isinstance(data, dict):
        return json.dumps(data, **COMPACT)
    log = data.get("tried_actions_log")
    if isinstance(log, list):
        # Lịch sử phòng này đã có trong <room_context>; chỉ giữ thao tác bị chặn / lỗi của phòng hiện tại
        room = log[-1].get("room") if log and isinstance(log[-1], Mapping) else None
        log = [e for e in log if isinstance(e, Mapping) and e.get("room") == room
               and (str(e.get("gate_verdict") or "").startswith("BLOCK") or e.get("ok") is False)]
        kept = log[-TRIED_LOG_KEEP:]
        slim = []
        for e in kept:
            if isinstance(e, Mapping):
                row = {k: e[k] for k in TRIED_FIELDS if k in e and e[k] not in ("", None)}
                if isinstance(row.get("detail"), str):
                    row["detail"] = row["detail"][:90]
                slim.append(row)
        data["tried_actions_log"] = slim
    return json.dumps(data, **COMPACT)


def _slim_fact(entry: Any) -> Any:
    if not isinstance(entry, Mapping):
        return entry
    return {k: entry[k] for k in FACT_FIELDS if k in entry and entry[k] not in ("", None)}


def _compact_facts(body: str) -> str:
    data = json.loads(body)
    if isinstance(data, dict):
        data = {k: _slim_fact(v) for k, v in data.items() if not str(k).startswith("_")}
    elif isinstance(data, list):
        data = [_slim_fact(v) for v in data]
    return json.dumps(data, **COMPACT)


def _compact_unverified(body: str) -> str:
    header, _, rest = body.partition("\n")
    if not rest.strip():
        return body
    data = json.loads(rest)
    if isinstance(data, list):
        data = [
            {k: v for k, v in e.items() if k in ("key", "value", "status")} if isinstance(e, Mapping) else e
            for e in data
        ]
    return header + "\n" + json.dumps(data, **COMPACT)


LONG_LINE = 60  # chỉ khử trùng lặp TOÀN CỤC cho đoạn văn dài; nhãn ngắn ("Xác nhận") giữ nguyên vị trí theo ngữ cảnh


def _dedupe_lines(text: str) -> str:
    seen_long: set[str] = set()
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        if out and out[-1] == s:
            continue  # lặp liền kề
        if len(s) >= LONG_LINE:
            if s in seen_long:
                continue
            seen_long.add(s)
        out.append(s)
    return "\n".join(out).strip()


_VISIBLE_RE = re.compile(r"(visible_text:\n)(.*?)(\n\ninteractive_refs:\n)", re.DOTALL)
_REFS_RE = re.compile(r"(interactive_refs:\n)(\[.*\])\s*$", re.DOTALL)


def _compact_snapshot(body: str) -> str:
    body = _VISIBLE_RE.sub(lambda m: m.group(1) + _dedupe_lines(m.group(2)) + m.group(3), body, count=1)

    def refs_repl(m: re.Match[str]) -> str:
        try:
            items = json.loads(m.group(2))
        except ValueError:
            return m.group(0)
        if not isinstance(items, list):
            return m.group(0)
        for it in items:
            if isinstance(it, dict):
                if it.get("input_type") in ("button", "submit", "text"):
                    it.pop("input_type")
                if it.get("autocomplete") == "off":
                    it.pop("autocomplete")
        lines = ",\n".join(json.dumps(it, **COMPACT) for it in items)
        return m.group(1) + "[\n" + lines + "\n]"

    return _REFS_RE.sub(refs_repl, body, count=1)


_NOTE_RE = re.compile(r"^- \[([^\]\n]+)\]: ", re.MULTILINE)


def _compact_room(body: str, snapshot: Mapping[str, Any]) -> str:
    """Bỏ phần đã có trong visible_text: cận cảnh đang mở và các dòng khung phòng lặp ở mọi ghi chú."""
    head, sep, tail = body.partition("\n\nCác trường đã điền")
    parts = _NOTE_RE.split(head)
    if len(parts) < 3:
        return body
    names = [str(x.get("name") or "") for x in (snapshot.get("refs") or [])]
    chrome = {n for n in names} | {"✕ Cất lại"}
    title = str(snapshot.get("text") or "").strip().splitlines()[:1]
    chrome |= set(title)
    out = [parts[0].rstrip("\n")]
    for k, txt in zip(parts[1::2], parts[2::2]):
        if f"Cất lại: {k}" in names:
            continue
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and ln.strip() not in chrome and ln.strip() != k]
        out.append(f"- [{k}]: " + "\n".join(lines))
    return "\n".join(out) + sep + tail


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Tinh gọn `default_prompt` trước khi runtime gắn vào `ctx["compressed_prompt"]` cho `run_agent_step`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k CompressContext

    Thiết kế (giữ nguyên mọi khối & khóa ngữ nghĩa, chỉ bỏ phần thừa):
      - JSON trong `<delegation>`, `<route_and_tools>` -> dạng gọn (bỏ thụt lề).
      - `<progress_log>`: giữ `rooms_completed`, `page_events` + 10 thao tác gần nhất (bỏ vân tay trùng lặp).
      - `<verified_facts>` / `<unverified_hypotheses>`: giữ key/value/status/durability (+ dòng UNVERIFIED_HEADER).
      - `<current_snapshot>`: bỏ dòng chữ lặp trong `visible_text`, mỗi ref 1 dòng JSON gọn (đủ mọi trường).
      - Mọi bước nén lỗi -> giữ nguyên khối đó; kết quả rỗng/quá dài -> trả `default_prompt`.
    """
    _ = (route, ctx)
    try:
        out = default_prompt
        out = _sub_block(out, "delegation", _compact_json)
        out = _sub_block(out, "progress_log", _compact_progress)
        out = _sub_block(out, "verified_facts", _compact_facts)
        out = _sub_block(out, "unverified_hypotheses", _compact_unverified)
        out = _sub_block(out, "route_and_tools", _compact_json)
        out = _sub_block(out, "room_context", lambda b: _compact_room(b, snapshot))
        out = _sub_block(out, "current_snapshot", _compact_snapshot)
    except Exception:  # noqa: BLE001
        return default_prompt
    if not out.strip() or len(out) > MAX_PROMPT_CHARS:
        return default_prompt if len(default_prompt) <= MAX_PROMPT_CHARS else default_prompt[:MAX_PROMPT_CHARS]
    return out
