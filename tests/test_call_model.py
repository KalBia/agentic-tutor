"""Retries of model calls made by the actors."""

import asyncio
import threading

import pytest

from agentic_tutor.agents.session_actor import ModelFailedError, call_model

pytestmark = pytest.mark.asyncio


def failing(times):
    calls = []

    def call(value):
        calls.append(threading.current_thread())
        if len(calls) <= times:
            raise ValueError("secret address")
        return value

    return call, calls


async def test_call_is_repeated_after_an_error_and_runs_outside_the_event_loop():
    call, calls = failing(2)
    assert await call_model(call, "ok", pauses=(0, 0)) == "ok"
    assert len(calls) == 3
    assert threading.main_thread() not in calls


async def test_third_error_in_a_row_ends_the_tries_without_quoting_the_message():
    call, calls = failing(9)
    with pytest.raises(ModelFailedError, match="^ValueError$"):
        await call_model(call, "ok", pauses=(0, 0))
    assert len(calls) == 3


async def test_cancellation_interrupts_the_pause():
    call, calls = failing(9)
    task = asyncio.create_task(call_model(call, "ok", pauses=(60, 60)))
    while not calls:
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) == 1
