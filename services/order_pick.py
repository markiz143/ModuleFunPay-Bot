from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Candidate:
    order_id: str
    title: str = ""
    lot_ids: set[int] = field(default_factory=set)
    note: str = ""


def by_order_id(candidates: list[Candidate], order_id: str | None) -> Candidate | None:
    if not order_id:
        return None
    wanted = str(order_id).strip().lstrip("#").upper()
    return next((c for c in candidates if str(c.order_id).upper() == wanted), None)


def only(candidates: list[Candidate]) -> Candidate | None:
    return candidates[0] if len(candidates) == 1 else None


def choices_text(candidates: list[Candidate], command: str, limit: int = 8) -> str:
    lines = ["У вас несколько заказов — напишите команду с номером нужного заказа:"]
    for candidate in candidates[:limit]:
        title = f" — {candidate.title[:60]}" if candidate.title else ""
        note = f" ({candidate.note})" if candidate.note else ""
        lines.append(f"• {command} #{candidate.order_id}{title}{note}")
    return "\n".join(lines)
