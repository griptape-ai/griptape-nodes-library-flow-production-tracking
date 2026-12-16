import pytest
from flow_tracking._kit.errors import StaleRunError
from flow_tracking._kit.session import HANDLE_KEY, HANDLE_RUN, RunRegistry, handle_fields, new_token, run_end_listeners


def test_token_shape():
    token = new_token()
    assert len(token) == len("20261204T124501-3fa9c1")
    assert token[8] == "T" and token[15] == "-"


def test_start_run_gives_a_context_and_handle_fields():
    reg = RunRegistry()
    ctx = reg.start_run("site|101|ShotGrid Session", total=20, session_label="ShotGrid Session")
    assert ctx.budget.total == 20
    handle = {"site": "x", "project": 101, **handle_fields(ctx)}
    assert reg.for_handle(handle) is ctx
    assert handle[HANDLE_KEY] == ctx.key and handle[HANDLE_RUN] == ctx.token


def test_new_run_ends_the_previous_one_and_calls_its_hooks():
    reg = RunRegistry()
    calls = []
    first = reg.start_run("k")
    first.live = object()
    first.on_end(lambda ctx, reason: calls.append((ctx.token, reason, ctx.live is not None)))
    second = reg.start_run("k")
    assert calls == [(first.token, "new run", True)]
    assert first.ended and first.live is None
    assert reg.get("k") is second
    with pytest.raises(StaleRunError, match="earlier run"):
        reg.get("k", first.token)


def test_end_run_and_end_all():
    reg = RunRegistry()
    reasons = []
    a = reg.start_run("a")
    b = reg.start_run("b")
    a.on_end(lambda _c, r: reasons.append(("a", r)))
    b.on_end(lambda _c, r: reasons.append(("b", r)))
    assert not reg.end_run("a", token="not-it")
    assert reg.end_run("a", "cancelled")
    assert not reg.end_run("a")
    assert reg.end_all("flow finished") == 1
    assert reasons == [("a", "cancelled"), ("b", "flow finished")]
    with pytest.raises(StaleRunError, match="Run the Session node again"):
        reg.get("b")


def test_a_broken_hook_does_not_block_the_next_run():
    reg = RunRegistry()
    ctx = reg.start_run("k")
    later = []

    def broken(_c, _r):
        raise RuntimeError("rollback failed")

    ctx.on_end(broken)
    ctx.on_end(lambda _c, r: later.append(r))
    reg.start_run("k")
    assert later == ["new run"]
    assert reg.hook_errors[0][0] == "k" and str(reg.hook_errors[0][2]) == "rollback failed"


def test_missing_handle():
    with pytest.raises(StaleRunError, match="Wire the Session node"):
        RunRegistry().for_handle(None)
    with pytest.raises(StaleRunError):
        RunRegistry().for_handle({HANDLE_KEY: "nope", HANDLE_RUN: "x"})


def test_run_end_listeners_end_runs():
    from griptape_nodes.retained_mode.events.execution_events import (
        ControlFlowCancelledEvent,
        ControlFlowResolvedEvent,
    )

    reg = RunRegistry()
    reasons = []
    reg.start_run("k").on_end(lambda _c, r: reasons.append(r))
    listeners = dict(run_end_listeners(reg))
    listeners[ControlFlowResolvedEvent](None)
    reg.start_run("k").on_end(lambda _c, r: reasons.append(r))
    listeners[ControlFlowCancelledEvent](None)
    assert reasons == ["flow finished", "cancelled"]
