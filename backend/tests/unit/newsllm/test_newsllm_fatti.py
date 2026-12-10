"""The same fact told by several sources (pure part): title similarity and the model's confirmation question."""

import json

import pytest

from smtrading.newsllm import fatti


def test_similarity_on_normalized_words():
    a = "Tesla cuts 2026 delivery outlook on weak demand"
    assert fatti.similarity(a, "TESLA CUTS 2026 DELIVERY OUTLOOK, ON WEAK DEMAND!") == 1.0
    assert fatti.similarity(a, "Tesla lowers 2026 delivery outlook as demand weakens") >= fatti.DOUBT_FROM
    assert fatti.similarity(a, "Apple launches a new iPhone") < fatti.DOUBT_FROM
    assert fatti.similarity("", a) == 0.0
    assert fatti.chiave("Fed cuts rates — again!") == fatti.chiave("FED CUTS RATES AGAIN")


def test_thresholds():
    assert (fatti.WINDOW.total_seconds(), fatti.SAME_AT, fatti.DOUBT_FROM) == (48 * 3600, 0.6, 0.3)


def test_same_fact_question_and_answer():
    body = fatti.same_fact_body("m", "Tesla cuts outlook", "Tesla lowers forecast")
    assert body["model"] == "m" and body["temperature"] == 0
    assert "Tesla cuts outlook" in body["messages"][-1]["content"]
    assert body["response_format"]["json_schema"]["schema"]["required"] == ["stesso"]
    assert fatti.parse_same(json.dumps({"stesso": True})) is True
    assert fatti.parse_same(json.dumps({"stesso": False})) is False
    with pytest.raises(ValueError):
        fatti.parse_same(json.dumps({"stesso": "si"}))
