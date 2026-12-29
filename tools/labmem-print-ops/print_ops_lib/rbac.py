"""Role-based access control (RBAC) policy for `labmem-print-ops`.

Roles:
    - ``admin``: Full system, member, dispatch, consumables, and outcome control.
    - ``captain``: Team captain; dispatch, consumables, outcomes, work orders.
    - ``mech_lead``: Mechanical lead; dispatch, consumables, outcomes, work orders.
    - ``mech``: Mechanical / print operator; dispatch, consumables, outcomes, work orders.
    - ``keeper``: Lab keeper; plate-swap confirmation, print outcome reporting
      (``succeeded`` / ``rework_required``), and work orders addressed strictly
      to ``captain`` or ``mech_lead`` members.
    - ``viewer``: Read-only access (including unauthenticated / unknown actors).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import PermissionDeniedError, ValidationError

VALID_ROLES: tuple[str, ...] = (
    "admin",
    "captain",
    "mech_lead",
    "mech",
    "keeper",
    "viewer",
)

SYSTEM_ROLES: frozenset[str] = frozenset({"admin"})
DISPATCH_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech"})
CONSUMABLE_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech"})
PLATE_SWAP_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech", "keeper"})
OUTCOME_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech", "keeper"})
ANY_WORK_ORDER_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech"})
KEEPER_WORK_ORDER_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead", "mech", "keeper"})
LEAD_ROLES: frozenset[str] = frozenset({"captain", "mech_lead"})
TICKET_PRIVILEGED_ROLES: frozenset[str] = frozenset({"admin", "captain", "mech_lead"})

VIEWER_ACTOR: dict[str, Any] = {
    "feishu_id": "",
    "display_name": "只读访客",
    "roles": ["viewer"],
    "tags": [],
    "active": True,
}


def normalize_roles(roles: Iterable[str] | None) -> list[str]:
    """Validate and deduplicate role names while preserving order."""
    if roles is None:
        return ["viewer"]
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in roles:
        role = str(raw).strip()
        if not role:
            continue
        if role not in VALID_ROLES:
            raise ValidationError(f"无效角色：{role}（可选：{', '.join(VALID_ROLES)}）")
        if role not in seen:
            seen.add(role)
            cleaned.append(role)
    if not cleaned:
        raise ValidationError("成员至少需要一个有效角色")
    return cleaned


def effective_roles(actor: Mapping[str, Any] | None) -> set[str]:
    """Return active roles for an actor; inactive or missing actors have no mutation roles."""
    if not actor:
        return {"viewer"}
    if not actor.get("active", True):
        return set()
    return {str(role).strip() for role in actor.get("roles") or [] if str(role).strip()}


def _has_any(actor: Mapping[str, Any] | None, allowed: frozenset[str]) -> bool:
    return bool(effective_roles(actor) & allowed)


def can_manage_system(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can manage members, roles, and system-level configuration."""
    return _has_any(actor, SYSTEM_ROLES)


def can_manage_dispatch(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can create/edit/reorder/start/cancel jobs and printer config."""
    return _has_any(actor, DISPATCH_ROLES)


def can_manage_consumables(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can create/edit/mount/adjust filament spools."""
    return _has_any(actor, CONSUMABLE_ROLES)


def can_report_plate_swap(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can report printer build-plate status changes."""
    return _has_any(actor, PLATE_SWAP_ROLES)


def can_report_outcome(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can report job completion (``succeeded`` or ``rework_required``)."""
    return _has_any(actor, OUTCOME_ROLES)


def can_send_any_work_order(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can address work orders to any active member."""
    return _has_any(actor, ANY_WORK_ORDER_ROLES)


def can_send_keeper_work_order(actor: Mapping[str, Any] | None) -> bool:
    """True if actor can create work orders (Keepers restricted to captain/mech_lead)."""
    return _has_any(actor, KEEPER_WORK_ORDER_ROLES)


def can_update_work_order(
    actor: Mapping[str, Any] | None,
    ticket: Mapping[str, Any],
) -> bool:
    """True if actor may update/acknowledge/resolve a specific work order ticket."""
    if not actor or not actor.get("active", True):
        return False
    if _has_any(actor, TICKET_PRIVILEGED_ROLES):
        return True
    actor_id = str(actor.get("feishu_id") or "").strip()
    if not actor_id:
        return False
    if actor_id == str(ticket.get("from_feishu_id") or "").strip():
        return True
    recipients = {str(item).strip() for item in (ticket.get("to_member_ids") or [])}
    return actor_id in recipients


def permissions_for_actor(actor: Mapping[str, Any] | None) -> dict[str, bool]:
    """Build the capability boolean map returned by ``/api/bootstrap``."""
    return {
        "can_manage_system": can_manage_system(actor),
        "can_manage_dispatch": can_manage_dispatch(actor),
        "can_manage_consumables": can_manage_consumables(actor),
        "can_report_plate_swap": can_report_plate_swap(actor),
        "can_report_outcome": can_report_outcome(actor),
        "can_send_any_work_order": can_send_any_work_order(actor),
        "can_send_keeper_work_order": can_send_keeper_work_order(actor),
        "can_broadcast_cards": can_manage_dispatch(actor),
    }


def require(allowed: bool, message: str) -> None:
    """Raise ``PermissionDeniedError`` (HTTP 403) when ``allowed`` is False."""
    if not allowed:
        raise PermissionDeniedError(message)


def is_lead_member(member: Mapping[str, Any]) -> bool:
    """Return True if an active member holds ``captain`` or ``mech_lead``."""
    if not member.get("active", True):
        return False
    return bool(set(member.get("roles") or []) & LEAD_ROLES)


def validate_keeper_recipients(
    actor: Mapping[str, Any] | None,
    recipient_members: list[Mapping[str, Any]],
) -> None:
    """Enforce Keeper work-order recipient restriction (captain or mech_lead only)."""
    if can_send_any_work_order(actor):
        return
    require(can_send_keeper_work_order(actor), "当前角色无权发起工单")
    for member in recipient_members:
        if not is_lead_member(member):
            raise PermissionDeniedError(
                f"Keeper 仅可将工单发送给 captain 或 mech_lead（不允许发送给：{member.get('feishu_id', '')}）"
            )
