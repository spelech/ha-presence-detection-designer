"""Room config compiler applying floorplan linkages, open-mode enforcement, and spillover rules."""

from __future__ import annotations

import copy
from typing import Any

from ..const import (
    CONF_BAYESIAN_OBSERVATIONS,
    CONF_BOUNDARY_ENTITIES,
    CONF_CONNECTED_ROOMS,
    CONF_INACTIVITY_TIMEOUT,
    CONF_MODE,
    CONF_ROOM_NAME,
    CONF_TRIGGER_ENTITIES,
    BayesianWeightPreset,
    Mode,
)
from ..engine.sensor_reliability import temper_observation_dict_reliability
from .floorplan_presets import OPEN_PLAN_MAIN_ROOMS


def _is_flaky_keypad_pir(entity_id: str) -> bool:
    """Return True for wall-keypad proximity PIR entities that should be stripped on compile."""
    low = str(entity_id).strip().lower()
    return "keypad" in low and "motion" in low


def apply_compiled_topology_to_config(
    config: dict[str, Any],
    compiled_topology: dict[str, Any],
) -> dict[str, Any]:
    """Consume compiled floorplan linkages, open-mode enforcement, and camera spillover rules into a room config."""
    updated = copy.deepcopy(config)
    room_name = str(updated.get(CONF_ROOM_NAME, ""))
    rules = compiled_topology.get("compiled_room_rules", {}).get(room_name)
    if not rules:
        return updated

    if not updated.get(CONF_CONNECTED_ROOMS):
        updated[CONF_CONNECTED_ROOMS] = list(rules.get("connected_rooms", []))

    if not rules.get("can_be_bounded", False) and (
        room_name in OPEN_PLAN_MAIN_ROOMS or not updated.get(CONF_BOUNDARY_ENTITIES)
    ):
        updated[CONF_MODE] = str(Mode.OPEN)
        updated[CONF_BOUNDARY_ENTITIES] = []

    if updated.get(CONF_INACTIVITY_TIMEOUT) is None and rules.get("recommended_inactivity_timeout"):
        updated[CONF_INACTIVITY_TIMEOUT] = int(rules["recommended_inactivity_timeout"])

    spillover_eids = set(rules.get("spillover_entities_to_downgrade", []) or [])

    if spillover_eids:
        triggers = [
            t
            for t in (updated.get(CONF_TRIGGER_ENTITIES, []) or [])
            if str(t.get("entity_id") if isinstance(t, dict) else t) not in spillover_eids
        ]
        updated[CONF_TRIGGER_ENTITIES] = triggers

    if updated.get(CONF_TRIGGER_ENTITIES):
        updated[CONF_TRIGGER_ENTITIES] = [
            t
            for t in (updated.get(CONF_TRIGGER_ENTITIES, []) or [])
            if not _is_flaky_keypad_pir(str(t.get("entity_id") if isinstance(t, dict) else t))
        ]

    raw_obs = updated.get(CONF_BAYESIAN_OBSERVATIONS, []) or []
    if isinstance(raw_obs, dict):
        obs_list: list[dict[str, Any]] = [
            {"entity_id": k, **v} if isinstance(v, dict) else {"entity_id": k}
            for k, v in raw_obs.items()
            if not _is_flaky_keypad_pir(str(k))
        ]
    else:
        obs_list = [
            o
            for o in raw_obs
            if isinstance(o, dict) and not _is_flaky_keypad_pir(str(o.get("entity_id", "")))
        ]

    new_obs: list[dict[str, Any]] = []
    for obs in obs_list:
        item = dict(obs)
        eid = str(item.get("entity_id", ""))
        if eid in spillover_eids:
            item["preset"] = str(BayesianWeightPreset.SUPPORTING)
            item["prob_given_true"] = 0.55
            item["prob_given_false"] = 0.20
        else:
            temper_observation_dict_reliability(item)
        new_obs.append(item)
    updated[CONF_BAYESIAN_OBSERVATIONS] = new_obs

    return updated
