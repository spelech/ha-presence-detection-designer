"""Single-owner Resident & Location Presence Resolver (`PERSON-01`..`PERSON-03`).

Resolves HA `person.*` entities, HA zones, GPS/Wi-Fi `device_tracker.*`, linked
`private_ble_device` trackers, and optional secondary corroborators (e.g. vehicle
trackers) into one immutable `HousePresenceContext` per tick.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_UNSET_STATES = frozenset({"", "unknown", "unavailable", "none"})
_HOME_STATES = frozenset({"home"})
_AWAY_STATES = frozenset({"not_home", "away"})

AUTO_GUEST_CAMERA_SUSTAIN_SEC = 30.0
AUTO_GUEST_MULTI_ROOM_WINDOW_SEC = 300.0
AUTO_GUEST_VACANT_CLEAR_SEC = 180.0


@dataclass(frozen=True)
class ResidentStatus:
    """Resolved location and BLE eligibility for one tracked household resident."""

    person_entity_id: str
    name: str
    status: str  # "home" | "away_zone" | "away" | "away_corroborated" | "unknown"
    zone: str | None
    ble_eligible: bool
    reason: str
    primary_trackers: tuple[str, ...] = ()
    linked_ble_trackers: tuple[str, ...] = ()
    secondary_trackers: tuple[str, ...] = ()

    @property
    def is_home(self) -> bool:
        return self.status == "home"

    @property
    def is_definitively_away(self) -> bool:
        return self.status in ("away_zone", "away", "away_corroborated")

    def to_dict(self) -> dict[str, Any]:
        return {
            "person_entity_id": self.person_entity_id,
            "name": self.name,
            "status": self.status,
            "zone": self.zone,
            "ble_eligible": self.ble_eligible,
            "reason": self.reason,
            "linked_ble_trackers": list(self.linked_ble_trackers),
        }


@dataclass(frozen=True)
class HousePresenceContext:
    """Immutable single-owner cross-domain presence snapshot for one evaluation tick."""

    ts: float
    residents: dict[str, ResidentStatus] = field(default_factory=dict)
    ble_tracker_eligibility: dict[str, tuple[bool, str]] = field(default_factory=dict)
    any_resident_home: bool = False
    all_residents_away: bool = False
    manual_guest_mode: bool = False
    auto_guest_active: bool = False
    effective_guest_mode: bool = False
    house_mode: str = "resident_home"  # "resident_home" | "guest" | "vacant"

    def is_ble_tracker_eligible(self, tracker_id: str) -> tuple[bool, str]:
        """Return (eligible, reason) for a BLE tracker; unlinked trackers default eligible."""
        key = str(tracker_id or "").strip()
        if not key:
            return True, "empty_id"
        if key in self.ble_tracker_eligibility:
            return self.ble_tracker_eligibility[key]
        low = key.lower()
        if low in self.ble_tracker_eligibility:
            return self.ble_tracker_eligibility[low]
        return True, "unlinked_ble_tracker"

    def summary_dict(self) -> dict[str, Any]:
        return {
            "house_mode": self.house_mode,
            "any_resident_home": self.any_resident_home,
            "all_residents_away": self.all_residents_away,
            "manual_guest_mode": self.manual_guest_mode,
            "auto_guest_active": self.auto_guest_active,
            "effective_guest_mode": self.effective_guest_mode,
            "residents": {k: v.to_dict() for k, v in self.residents.items()},
        }


def _iter_person_states(hass: Any) -> list[Any]:
    """Safely enumerate all `person.*` HA state objects across live HA and test harnesses."""
    states_obj = getattr(hass, "states", None)
    if states_obj is None:
        return []
    for method_name in ("async_all", "all"):
        fn = getattr(states_obj, method_name, None)
        if callable(fn):
            try:
                items = fn("person")
                if items is not None:
                    return list(items)
            except TypeError:
                try:
                    items = fn()
                    if items is not None:
                        return [
                            s
                            for s in items
                            if str(getattr(s, "entity_id", "")).startswith("person.")
                        ]
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
    raw_map = getattr(states_obj, "_states", None)
    if isinstance(raw_map, dict):
        return [s for eid, s in raw_map.items() if str(eid).startswith("person.") and s is not None]
    return []


def _get_state_obj(hass: Any, entity_id: str) -> Any:
    states_obj = getattr(hass, "states", None)
    if states_obj is None or not entity_id:
        return None
    getter = getattr(states_obj, "get", None)
    if callable(getter):
        return getter(entity_id)
    return None


def _is_ble_tracker_entity(entity_id: str, state_obj: Any = None) -> bool:
    low = str(entity_id or "").strip().lower()
    if low.startswith("device_tracker.private_ble_device_") or "_ble_" in low:
        return True
    if low.endswith("_ble") or low.startswith("private_ble."):
        return True
    attrs = getattr(state_obj, "attributes", None) or {}
    return str(attrs.get("source_type") or "").strip().lower() == "bluetooth_le"


def _classify_location_state(raw_state: Any) -> tuple[str, str | None]:
    """Classify an HA person/device_tracker state string into (kind, zone_name)."""
    text = str(raw_state or "").strip()
    low = text.lower()
    if low in _UNSET_STATES:
        return "unknown", None
    if low in _HOME_STATES:
        return "home", "home"
    if low in _AWAY_STATES:
        return "away", None
    return "away_zone", text


class ResidentPresenceResolver:
    """Single-owner cross-domain resolver for residents, BLE eligibility, and auto-Guest Mode."""

    def __init__(
        self,
        *,
        camera_sustain_sec: float = AUTO_GUEST_CAMERA_SUSTAIN_SEC,
        multi_room_window_sec: float = AUTO_GUEST_MULTI_ROOM_WINDOW_SEC,
        vacant_clear_sec: float = AUTO_GUEST_VACANT_CLEAR_SEC,
    ) -> None:
        self.camera_sustain_sec = max(5.0, float(camera_sustain_sec))
        self.multi_room_window_sec = max(30.0, float(multi_room_window_sec))
        self.vacant_clear_sec = max(15.0, float(vacant_clear_sec))
        self._away_cam_sustained_since: dict[str, float] = {}
        self._away_recent_rooms: dict[str, float] = {}
        self._all_rooms_clear_since: float | None = None
        self._auto_guest_active: bool = False
        self.last_context: HousePresenceContext | None = None

    def reset_auto_guest(self) -> None:
        """Clear auto-Guest Mode tracking state."""
        self._away_cam_sustained_since.clear()
        self._away_recent_rooms.clear()
        self._all_rooms_clear_since = None
        self._auto_guest_active = False

    def _discover_resident_entities(
        self,
        hass: Any,
        global_settings: dict[str, Any],
    ) -> list[str]:
        explicit = global_settings.get("resident_persons")
        if isinstance(explicit, (list, tuple)) and explicit:
            return [str(e).strip() for e in explicit if str(e).strip()]

        profiles = global_settings.get("resident_profiles")
        discovered: list[str] = []
        if isinstance(profiles, dict):
            for peid in profiles:
                p_str = str(peid).strip()
                if p_str.startswith("person.") and p_str not in discovered:
                    discovered.append(p_str)

        for st in _iter_person_states(hass):
            eid = str(getattr(st, "entity_id", "") or "").strip()
            if not eid or eid in discovered:
                continue
            attrs = getattr(st, "attributes", None) or {}
            trackers = attrs.get("device_trackers") or ()
            if isinstance(trackers, (list, tuple)) and any(str(t).strip() for t in trackers):
                discovered.append(eid)
        return discovered

    def _resolve_one_resident(
        self,
        hass: Any,
        person_eid: str,
        profile: dict[str, Any] | None,
    ) -> ResidentStatus:
        prof = profile if isinstance(profile, dict) else {}
        st = _get_state_obj(hass, person_eid)
        attrs = getattr(st, "attributes", None) or {}
        name = str(attrs.get("friendly_name") or person_eid.split(".", 1)[-1]).strip()

        raw_trackers = attrs.get("device_trackers") or ()
        primary_trackers: list[str] = []
        linked_ble: list[str] = []
        for t in raw_trackers if isinstance(raw_trackers, (list, tuple)) else ():
            tid = str(t).strip()
            if not tid:
                continue
            t_st = _get_state_obj(hass, tid)
            if _is_ble_tracker_entity(tid, t_st):
                if tid not in linked_ble:
                    linked_ble.append(tid)
            elif tid not in primary_trackers:
                primary_trackers.append(tid)

        for extra_ble in prof.get("ble_trackers") or ():
            eid = str(extra_ble).strip()
            if eid and eid not in linked_ble:
                linked_ble.append(eid)

        secondary_trackers = [
            str(s).strip() for s in (prof.get("secondary_trackers") or ()) if str(s).strip()
        ]

        # 1) Evaluate person entity state first
        p_kind, p_zone = _classify_location_state(getattr(st, "state", None) if st else None)
        if p_kind == "home":
            return ResidentStatus(
                person_entity_id=person_eid,
                name=name,
                status="home",
                zone="home",
                ble_eligible=True,
                reason=f"{person_eid}=home",
                primary_trackers=tuple(primary_trackers),
                linked_ble_trackers=tuple(linked_ble),
                secondary_trackers=tuple(secondary_trackers),
            )
        if p_kind == "away_zone":
            return ResidentStatus(
                person_entity_id=person_eid,
                name=name,
                status="away_zone",
                zone=p_zone,
                ble_eligible=False,
                reason=f"{person_eid}={p_zone}",
                primary_trackers=tuple(primary_trackers),
                linked_ble_trackers=tuple(linked_ble),
                secondary_trackers=tuple(secondary_trackers),
            )

        # 2) Inspect primary non-BLE trackers (GPS/Wi-Fi) — any primary tracker at home
        # overrides a bare `not_home` GPS blip (not contradicted by a named away zone).
        primary_away_reason: str | None = None
        primary_away_zone: str | None = None
        primary_away_kind: str | None = None
        for pt in primary_trackers:
            pt_st = _get_state_obj(hass, pt)
            t_kind, t_zone = _classify_location_state(
                getattr(pt_st, "state", None) if pt_st else None
            )
            if t_kind == "home":
                return ResidentStatus(
                    person_entity_id=person_eid,
                    name=name,
                    status="home",
                    zone="home",
                    ble_eligible=True,
                    reason=f"{pt}=home",
                    primary_trackers=tuple(primary_trackers),
                    linked_ble_trackers=tuple(linked_ble),
                    secondary_trackers=tuple(secondary_trackers),
                )
            if t_kind in ("away_zone", "away") and primary_away_reason is None:
                primary_away_kind = t_kind
                primary_away_zone = t_zone
                primary_away_reason = f"{pt}={t_zone or 'not_home'}"

        if p_kind == "away":
            return ResidentStatus(
                person_entity_id=person_eid,
                name=name,
                status="away",
                zone=None,
                ble_eligible=False,
                reason=f"{person_eid}=not_home",
                primary_trackers=tuple(primary_trackers),
                linked_ble_trackers=tuple(linked_ble),
                secondary_trackers=tuple(secondary_trackers),
            )

        if primary_away_kind is not None and primary_away_reason is not None:
            return ResidentStatus(
                person_entity_id=person_eid,
                name=name,
                status=primary_away_kind,
                zone=primary_away_zone,
                ble_eligible=False,
                reason=primary_away_reason,
                primary_trackers=tuple(primary_trackers),
                linked_ble_trackers=tuple(linked_ble),
                secondary_trackers=tuple(secondary_trackers),
            )

        # 3) All primary sources unknown -> optional secondary corroborators (e.g. vehicle)
        if secondary_trackers:
            sec_results = []
            for sec in secondary_trackers:
                sec_st = _get_state_obj(hass, sec)
                sec_results.append(
                    (
                        sec,
                        *_classify_location_state(
                            getattr(sec_st, "state", None) if sec_st else None
                        ),
                    )
                )
            if sec_results and all(kind in ("away_zone", "away") for _, kind, _ in sec_results):
                first_sec, _, first_zone = sec_results[0]
                return ResidentStatus(
                    person_entity_id=person_eid,
                    name=name,
                    status="away_corroborated",
                    zone=first_zone,
                    ble_eligible=False,
                    reason=f"secondary:{first_sec}={first_zone or 'not_home'}",
                    primary_trackers=tuple(primary_trackers),
                    linked_ble_trackers=tuple(linked_ble),
                    secondary_trackers=tuple(secondary_trackers),
                )

        return ResidentStatus(
            person_entity_id=person_eid,
            name=name,
            status="unknown",
            zone=None,
            ble_eligible=True,
            reason=f"{person_eid}=unknown",
            primary_trackers=tuple(primary_trackers),
            linked_ble_trackers=tuple(linked_ble),
            secondary_trackers=tuple(secondary_trackers),
        )

    def _update_auto_guest(
        self,
        *,
        now_ts: float,
        all_residents_away: bool,
        auto_guest_enabled: bool,
        occupied_rooms: Iterable[str],
        camera_confirmed_rooms: Iterable[str],
    ) -> bool:
        if not all_residents_away or not auto_guest_enabled:
            self.reset_auto_guest()
            return False

        occ_set = {str(r) for r in occupied_rooms if str(r)}
        cam_set = {str(r) for r in camera_confirmed_rooms if str(r)}

        for r in occ_set:
            self._away_recent_rooms[r] = now_ts
        cutoff = now_ts - self.multi_room_window_sec
        self._away_recent_rooms = {
            r: ts for r, ts in self._away_recent_rooms.items() if ts >= cutoff
        }

        for r in list(self._away_cam_sustained_since):
            if r not in cam_set:
                del self._away_cam_sustained_since[r]
        for r in cam_set:
            self._away_cam_sustained_since.setdefault(r, now_ts)

        if occ_set:
            self._all_rooms_clear_since = None
        else:
            if self._all_rooms_clear_since is None:
                self._all_rooms_clear_since = now_ts
            elif (now_ts - self._all_rooms_clear_since) >= self.vacant_clear_sec:
                self._auto_guest_active = False
                self._away_recent_rooms.clear()

        sustained_cam = any(
            (now_ts - started) >= self.camera_sustain_sec
            for started in self._away_cam_sustained_since.values()
        )
        multi_room = len(self._away_recent_rooms) >= 2
        if sustained_cam or multi_room:
            self._auto_guest_active = True

        return self._auto_guest_active

    def evaluate(
        self,
        hass: Any,
        global_settings: dict[str, Any] | None,
        *,
        now_ts: float,
        occupied_rooms: Iterable[str] = (),
        camera_confirmed_rooms: Iterable[str] = (),
        ble_hub: Any = None,
        update_auto_guest: bool = True,
    ) -> HousePresenceContext:
        """Resolve all residents, BLE tracker eligibility, and house/auto-guest mode."""
        gs = global_settings if isinstance(global_settings, dict) else {}
        profiles = (
            gs.get("resident_profiles") if isinstance(gs.get("resident_profiles"), dict) else {}
        )
        manual_guest = bool(gs.get("guest_mode_enabled", False))
        auto_guest_enabled = bool(gs.get("auto_guest_mode_enabled", True))

        resident_eids = self._discover_resident_entities(hass, gs)
        residents: dict[str, ResidentStatus] = {}
        ble_eligibility: dict[str, tuple[bool, str]] = {}

        resolver = getattr(ble_hub, "resolver", None) if ble_hub is not None else None
        for peid in resident_eids:
            status = self._resolve_one_resident(hass, peid, profiles.get(peid))
            residents[peid] = status
            for ble_eid in status.linked_ble_trackers:
                ble_eligibility[ble_eid] = (status.ble_eligible, status.reason)
                ble_eligibility[ble_eid.lower()] = (status.ble_eligible, status.reason)
                if resolver is not None and callable(getattr(resolver, "resolve_alias", None)):
                    canonical = resolver.resolve_alias(ble_eid)
                    if canonical:
                        ble_eligibility[canonical] = (status.ble_eligible, status.reason)
                        ble_eligibility[canonical.lower()] = (status.ble_eligible, status.reason)

        any_home = any(r.is_home for r in residents.values())
        all_away = bool(residents) and all(r.is_definitively_away for r in residents.values())

        if update_auto_guest:
            auto_guest = self._update_auto_guest(
                now_ts=now_ts,
                all_residents_away=all_away,
                auto_guest_enabled=auto_guest_enabled and not manual_guest,
                occupied_rooms=occupied_rooms,
                camera_confirmed_rooms=camera_confirmed_rooms,
            )
        else:
            auto_guest = bool(
                self._auto_guest_active and all_away and auto_guest_enabled and not manual_guest
            )
        effective_guest = manual_guest or auto_guest

        if effective_guest:
            house_mode = "guest"
        elif any_home:
            house_mode = "resident_home"
        elif all_away:
            house_mode = "vacant"
        else:
            house_mode = "resident_home"

        ctx = HousePresenceContext(
            ts=float(now_ts),
            residents=residents,
            ble_tracker_eligibility=ble_eligibility,
            any_resident_home=any_home,
            all_residents_away=all_away,
            manual_guest_mode=manual_guest,
            auto_guest_active=auto_guest,
            effective_guest_mode=effective_guest,
            house_mode=house_mode,
        )
        self.last_context = ctx
        return ctx
