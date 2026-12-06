"""Tests for the pure admission decision (Z4 case table)."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

import pytest

from vramq.admission import (
    AdmissionError,
    Request,
    evaluate,
    next_to_admit,
    queue_order,
)
from vramq.gpu import Gpu


def _gpu(
    total: int,
    free: int,
    *,
    external: int = 0,
    known: bool = True,
) -> Gpu:
    return Gpu(
        name="fake",
        total_mb=total,
        free_mb=free,
        external_mb=external,
        external_known=known,
    )


def _entry(
    vram_mb: int,
    *,
    exclusive: bool = False,
    priority: int = 0,
    seq: int = 0,
) -> dict[str, Any]:
    return {
        "vram_mb": vram_mb,
        "exclusive": exclusive,
        "priority": priority,
        "seq": seq,
    }


def _state(
    reservations: dict[str, dict[str, Any]] | None = None,
    waiters: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "reservations": reservations or {},
        "waiters": waiters or {},
    }


@dataclass(frozen=True)
class _UnknownGpu:
    total_mb: int | None = None
    free_mb: int | None = None
    external_mb: int = 0
    external_known: bool = True


def test_1_empty_card_runs() -> None:
    decision = evaluate(Request(vram_mb=8000), _state(), _gpu(16311, 16311))
    assert decision.verdict == "run"
    assert decision.budget_mb == 16311 - 512


def test_2_allocated_reservation_is_not_subtracted_twice() -> None:
    state = _state({"r1": _entry(12000)})
    decision = evaluate(Request(vram_mb=1000), state, _gpu(16000, 4000))
    assert decision.available_mb == 4000


def test_3_registered_but_unallocated_reservation_is_pending() -> None:
    state = _state({"r1": _entry(12000)})
    decision = evaluate(Request(vram_mb=1000), state, _gpu(16000, 16000))
    assert decision.available_mb == 4000


def test_4_unknown_external_usage_counts_all_committed_as_pending() -> None:
    state = _state({"r1": _entry(12000)})
    decision = evaluate(Request(vram_mb=1000), state, _gpu(16000, 4000, known=False))
    assert decision.available_mb == 0


def test_5_request_larger_than_card_is_rejected_with_both_numbers() -> None:
    decision = evaluate(Request(vram_mb=20000), _state(), _gpu(16311, 16311))
    assert decision.verdict == "reject"
    assert "20000" in decision.reason
    assert "16311" in decision.reason


def test_6_request_above_card_minus_margin_is_rejected() -> None:
    decision = evaluate(Request(vram_mb=16000), _state(), _gpu(16311, 16311))
    assert decision.verdict == "reject"


def test_7_live_exclusive_reservation_blocks_the_queue() -> None:
    state = _state(
        {"r1": _entry(8000, exclusive=True)},
        {"w1": _entry(1000, seq=1), "w2": _entry(1000, seq=2)},
    )
    decision = evaluate(Request(vram_mb=1000), state, _gpu(16000, 8000))
    assert decision.verdict == "wait"
    assert "exclusive" in decision.reason


def test_8_exclusive_request_needs_an_empty_card() -> None:
    state = _state({"r1": _entry(4000)})
    decision = evaluate(Request(vram_mb=1000, exclusive=True), state, _gpu(16000, 12000))
    assert decision.verdict == "wait"
    assert "exclusive" in decision.reason


def test_9_exclusive_request_runs_on_empty_card() -> None:
    decision = evaluate(Request(vram_mb=1000, exclusive=True), _state(), _gpu(16000, 16000))
    assert decision.verdict == "run"


def test_10_zero_margin_admits_exactly_the_free_memory() -> None:
    decision = evaluate(
        Request(vram_mb=16000),
        _state(),
        _gpu(16000, 16000),
        margin_mb=0,
    )
    assert decision.verdict == "run"


def test_11_negative_margin_is_an_error() -> None:
    with pytest.raises(AdmissionError):
        evaluate(Request(vram_mb=1000), _state(), _gpu(16000, 16000), margin_mb=-1)


def test_12_zero_vram_request_is_an_error() -> None:
    with pytest.raises(AdmissionError):
        evaluate(Request(vram_mb=0), _state(), _gpu(16000, 16000))


def test_13_unknown_vram_never_admits_work() -> None:
    decision = evaluate(Request(vram_mb=1000), _state(), _UnknownGpu())
    assert decision.verdict == "wait"
    assert decision.reason == "VRAM is unknown"
    assert decision.available_mb is None
    assert decision.budget_mb is None


def test_14_queue_order_uses_priority_then_arrival() -> None:
    state = _state(
        waiters={
            "w5b": _entry(1000, priority=5, seq=1),
            "w1": _entry(1000, priority=1, seq=2),
            "w5a": _entry(1000, priority=5, seq=0),
        }
    )
    assert queue_order(state) == ["w5a", "w5b", "w1"]


def test_15_next_to_admit_only_looks_at_the_head() -> None:
    state = _state(
        waiters={
            "big": _entry(9600, priority=10, seq=1),
            "small": _entry(1000, priority=0, seq=2),
        }
    )
    # The head does not fit (budget 9488), the second entry would: still None.
    assert next_to_admit(state, _gpu(20000, 10000)) is None
    # With room for the head, the head is admitted, not the smaller entry.
    assert next_to_admit(state, _gpu(20000, 20000)) == "big"


def test_16_empty_queue_admits_nobody() -> None:
    assert next_to_admit(_state(), _gpu(16000, 16000)) is None


def test_17_evaluate_does_not_modify_state() -> None:
    state = _state(
        {"r1": _entry(4000, seq=1)},
        {"w1": _entry(2000, priority=2, seq=2)},
    )
    before = copy.deepcopy(state)
    evaluate(Request(vram_mb=1000), state, _gpu(16000, 12000))
    assert state == before
