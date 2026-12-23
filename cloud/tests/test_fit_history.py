"""Limit work on long histories while preserving the stored JSON and cut flag."""

from __future__ import annotations

import json

import pytest

from nanomuse_cloud import service


@pytest.mark.parametrize("count", [4, 5, 12, 40])
def test_fit_history_uses_exact_json_lengths(count: int) -> None:
    messages = [{"role": "user", "content": [{"type": "text", "text": f'{i} "汉字" 🐾\n' * (i % 4 + 1)}]} for i in range(count)]
    before = json.dumps(messages, ensure_ascii=False)
    assert service._fit_messages(messages, len(before)) == (before, False)
    for start in range(2, count - 1):
        expected = json.dumps([messages[0], *messages[start:]], ensure_ascii=False)
        for budget in (len(expected), len(expected) + 1):
            assert service._fit_messages(messages, budget) == (expected, True)
    assert json.dumps(messages, ensure_ascii=False) == before


def test_fit_history_does_not_serialize_all_previous_messages_on_each_drop(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = [{"role": "user", "content": "x" * 250 + str(i)} for i in range(4096)]
    original = json.dumps
    encoded = 0

    def measured(obj: object, *, ensure_ascii: bool) -> str:
        nonlocal encoded
        text = original(obj, ensure_ascii=ensure_ascii)
        encoded += len(text)
        return text

    limit = 5000
    full = original(messages, ensure_ascii=False)
    monkeypatch.setattr(service.json, "dumps", measured)
    text, cut = service._fit_messages(messages, limit)
    assert cut and len(text) <= limit and encoded < len(full) * 2
    kept = json.loads(text)
    assert kept[0] == messages[0] and kept[1:] == messages[1 - len(kept) :]
    assert len(original([messages[0], *messages[-len(kept) :]], ensure_ascii=False)) > limit
