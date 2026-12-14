"""Mô-đun [2] — Quan sát DOM & Cây WAI-ARIA thuần túy (`harness/agent/perception.py`, 0 phụ thuộc `memory`)."""
from __future__ import annotations

from typing import Any

from harness.runtime.agent_dom import aria_tree, collect_raw, wait_dom_settled
from harness.runtime.types import MAX_SNAPSHOT_CHARS, RefItem, Snapshot

# Ngưỡng opacity dưới mức này được xem là phần tử tàng hình (bẫy giao diện ẩn khỏi mắt người dùng)
INVISIBLE_OPACITY = 0.05
# Số vòng chờ tối đa khi cụm điều khiển còn `aria-busy` / fetch đang chờ (có giới hạn để không treo)
MAX_SETTLE_ROUNDS = 6
SETTLE_PAUSE_MS = 150


def _is_busy(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    try:
        pending = int(raw.get("pending_fetch") or 0)
    except (TypeError, ValueError):
        pending = 0
    return bool(raw.get("busy")) or pending > 0


def _opacity(it: Any) -> float:
    try:
        return float(it.get("opacity", 1.0))
    except (TypeError, ValueError):
        return 1.0


def observe_page(page: Any, seq: int) -> Snapshot:
    """Thu thập `Snapshot` DOM/WAI-ARIA sạch từ trình duyệt (tách biệt hoàn toàn khỏi Working Memory).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Perception   # $0, kiểm lọc opacity & cấu trúc Snapshot

    Thiết kế:
      - Chờ `wait_dom_settled` rồi chụp; nếu trang còn `aria-busy="true"` hoặc fetch đang chờ thì chờ thêm
        tối đa `MAX_SETTLE_ROUNDS` vòng (có giới hạn — không treo trên trang giả lập).
      - Loại 100% phần tử có opacity hiệu dụng < 0.05 khỏi `refs` (nút bẫy tàng hình).
      - Giữ vân tay `role|name|region` do runtime tính; cắt `text` <= MAX_SNAPSHOT_CHARS.
    """
    snap_id = f"s{seq}"

    wait_dom_settled(page)
    raw = collect_raw(page, snap_id)
    rounds = 0
    while _is_busy(raw) and rounds < MAX_SETTLE_ROUNDS:
        rounds += 1
        page.wait_for_timeout(SETTLE_PAUSE_MS)
        wait_dom_settled(page)
        raw = collect_raw(page, snap_id)

    refs: list[RefItem] = []
    for it in raw.get("items") or []:
        if _opacity(it) < INVISIBLE_OPACITY:
            continue  # nút bẫy tàng hình: mô hình không bao giờ nhìn thấy
        refs.append({
            "ref": it["ref"],
            "role": it["role"],
            "name": it["accessible_name"],
            "region": it["region"],
            "in_dialog": it["in_dialog"],
            "tag": it["tag"],
            "input_type": it["input_type"],
            "native_id": it["native_id"],
            "autocomplete": it["autocomplete"],
            "aria_invalid": it["aria_invalid"],
            "described_by": it["described_by"],
            "options": it["options"],
            "checked": it["checked"],
            "href": it["href"],
            "src": it["src"],
            "opacity": it["opacity"],
            "bbox": it["bbox"],
            "fingerprint": it["fingerprint"],
        })

    return {
        "snapshot_id": snap_id,
        "refs": refs,
        "text": str(raw.get("text") or "")[:MAX_SNAPSHOT_CHARS],
        "ax_tree": aria_tree(page),
        "alerts": list(raw.get("alerts") or []),
        "statuses": list(raw.get("statuses") or []),
        "url": str(raw.get("url") or ""),
    }
