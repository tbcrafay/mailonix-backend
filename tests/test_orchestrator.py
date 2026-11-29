"""Orchestrator (WP2): sab checks ek saath, timeout, toota check = unavailable, scan nahi rukta."""

import asyncio
import time

from mailonix.checks.base import Check
from mailonix.checks.header_auth import HeaderAuthCheck
from mailonix.checks.testing import BrokenCheck, SlowCheck
from mailonix.contracts import Signal, SignalStatus
from mailonix.gateway.orchestrator import Orchestrator


class SleepyCheck(Check):
    name = "sleepy"
    group = "A"
    default_params = {"seconds": 0.2}

    async def run(self, email) -> Signal:
        await asyncio.sleep(self.params["seconds"])
        return self.ok(0.1)


class WrongNameCheck(Check):
    name = "wrong_name"
    group = "A"

    async def run(self, email) -> Signal:
        return Signal(module="kisi_aur_ka", status=SignalStatus.ABSTAINED)


async def test_runs_all_in_order(make_email):
    sigs = await Orchestrator([HeaderAuthCheck(), BrokenCheck()], 5).run(make_email(reply_to="x@other.test"))
    assert [s.module for s in sigs] == ["header_auth", "broken_check"]
    assert sigs[0].value == 0.6


async def test_broken_check_becomes_unavailable(make_email):
    _, broken = await Orchestrator([HeaderAuthCheck(), BrokenCheck()], 5).run(make_email())
    assert broken.status is SignalStatus.UNAVAILABLE and broken.value is None
    assert broken.reasons[0].code == "check_error" and broken.details["error"] == "RuntimeError"


async def test_slow_check_times_out_others_finish(make_email):
    start = time.perf_counter()
    header, slow = await Orchestrator([HeaderAuthCheck(), SlowCheck({"sleep_seconds": 10})], 0.2).run(make_email())
    assert time.perf_counter() - start < 1.0
    assert header.status is SignalStatus.OK
    assert slow.status is SignalStatus.UNAVAILABLE and slow.reasons[0].code == "timeout"


async def test_checks_run_in_parallel(make_email):
    start = time.perf_counter()
    sigs = await Orchestrator([SleepyCheck(), SleepyCheck(), SleepyCheck()], 5).run(make_email())
    assert time.perf_counter() - start < 0.45          # ek ke baad ek hote to 0.6 s
    assert all(s.status is SignalStatus.OK for s in sigs)


async def test_latency_filled(make_email):
    (sig,) = await Orchestrator([SleepyCheck({"seconds": 0.05})], 5).run(make_email())
    assert sig.latency_ms >= 40


async def test_signal_for_wrong_module_rejected(make_email):
    (sig,) = await Orchestrator([WrongNameCheck()], 5).run(make_email())
    assert sig.module == "wrong_name" and sig.status is SignalStatus.UNAVAILABLE
    assert sig.reasons[0].code == "bad_signal"
