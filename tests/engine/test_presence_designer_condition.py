"""Test Presence Detection Designer condition evaluator."""

from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer.const import ConditionOperator
from custom_components.presence_detection_designer.engine.condition_evaluator import (
    evaluate_all,
    evaluate_condition,
)


@pytest.mark.requirement("CAUSAL-02", category="CAUSAL", req_type="PositiveFeature")
def test_evaluate_condition_equals():
    """@requirement CAUSAL-02: Equals operator handles case-insensitivity, attributes, and unknown/unavailable."""
    cond = {
        "entity_id": "media_player.tv",
        "operator": ConditionOperator.EQUALS,
        "state": "playing",
    }
    assert evaluate_condition(cond, "playing") is True
    assert evaluate_condition(cond, "Playing") is True
    assert evaluate_condition(cond, "paused") is False
    assert evaluate_condition(cond, None) is False
    assert evaluate_condition(cond, "unknown") is False
    assert evaluate_condition(cond, "unavailable") is False

    attr_cond = {
        "entity_id": "media_player.tv",
        "operator": ConditionOperator.EQUALS,
        "attribute": "source",
        "state": "HDMI 1",
    }
    assert evaluate_condition(attr_cond, "playing", {"source": "hdmi 1"}) is True
    assert evaluate_condition(attr_cond, "playing", {}) is False
    assert evaluate_condition(attr_cond, "playing", None) is False


@pytest.mark.requirement("CAUSAL-02", category="CAUSAL", req_type="PositiveFeature")
def test_evaluate_condition_not_equals():
    """@requirement CAUSAL-02: Not-equals operator returns False on None, unknown, and unavailable."""
    cond = {
        "entity_id": "media_player.tv",
        "operator": ConditionOperator.NOT_EQUALS,
        "state": "off",
    }
    assert evaluate_condition(cond, "playing") is True
    assert evaluate_condition(cond, "idle") is True
    assert evaluate_condition(cond, "off") is False
    assert evaluate_condition(cond, "Off") is False
    assert evaluate_condition(cond, None) is False
    assert evaluate_condition(cond, "unknown") is False
    assert evaluate_condition(cond, "unavailable") is False


@pytest.mark.requirement("CAUSAL-02", category="CAUSAL", req_type="PositiveFeature")
def test_evaluate_condition_numeric_and_in():
    """@requirement CAUSAL-02: Numeric operators enforce strict > / < boundaries and IN operator matches lists."""
    cond_gt = {
        "entity_id": "sensor.tv_power",
        "operator": ConditionOperator.GREATER_THAN,
        "state": "25.0",
    }
    assert evaluate_condition(cond_gt, "25.01") is True
    assert evaluate_condition(cond_gt, "25.0") is False  # strict > boundary
    assert evaluate_condition(cond_gt, "10.0") is False
    assert evaluate_condition(cond_gt, "not_a_number") is False
    assert evaluate_condition(cond_gt, "unknown") is False
    assert evaluate_condition(cond_gt, "unavailable") is False

    cond_lt = {
        "entity_id": "sensor.light_level",
        "operator": ConditionOperator.LESS_THAN,
        "state": "50",
    }
    assert evaluate_condition(cond_lt, "49.99") is True
    assert evaluate_condition(cond_lt, "50") is False  # strict < boundary
    assert evaluate_condition(cond_lt, "80") is False

    cond_in = {
        "entity_id": "media_player.tv",
        "operator": ConditionOperator.IN,
        "state": "playing, paused",
    }
    assert evaluate_condition(cond_in, "playing") is True
    assert evaluate_condition(cond_in, "paused") is True
    assert evaluate_condition(cond_in, "idle") is False


@pytest.mark.requirement("CAUSAL-02", category="CAUSAL", req_type="PositiveFeature")
def test_evaluate_all_boundaries():
    """@requirement CAUSAL-02: evaluate_all handles empty lists, missing entity_id, and None states safely."""
    assert evaluate_all([], lambda _: None) == (False, [])
    assert evaluate_all(
        [{"operator": ConditionOperator.EQUALS, "state": "on"}], lambda _: None
    ) == (
        False,
        [],
    )

    conditions = [
        {
            "entity_id": "media_player.tv",
            "operator": ConditionOperator.EQUALS,
            "state": "playing",
        },
        {
            "entity_id": "light.lamp",
            "operator": ConditionOperator.EQUALS,
            "state": "on",
        },
        {
            "entity_id": "sensor.missing",
            "operator": ConditionOperator.EQUALS,
            "state": "on",
        },
    ]

    mock_state_tv = MagicMock(state="playing", attributes={})
    mock_state_lamp = MagicMock(state="off", attributes={})

    def state_getter(entity_id: str):
        if entity_id == "media_player.tv":
            return mock_state_tv
        if entity_id == "light.lamp":
            return mock_state_lamp
        return None

    any_active, active_descriptions = evaluate_all(conditions, state_getter)
    assert any_active is True
    assert len(active_descriptions) == 1
    assert "media_player.tv equals playing" in active_descriptions[0]
