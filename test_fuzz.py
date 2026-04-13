#!/usr/bin/env python3
"""Fuzz tests for battle_station.

Goal: prove the bot never crashes and never grows state without bound under
adversarial input. Uses stdlib `random` only (no extra deps), with a fixed
seed so failures reproduce. Set BATTLE_FUZZ_SEED=<int> or BATTLE_FUZZ_ITERS=<n>
to override.
"""

import gc
import os
import random
import resource
import string
import threading
import tracemalloc
import unittest
from collections import deque
from typing import List

from battle_station import AntiFlood, Config, make_mask, parse_irc_line

SEED = int(os.environ.get("BATTLE_FUZZ_SEED", "1337"))
ITERS = int(os.environ.get("BATTLE_FUZZ_ITERS", "5000"))


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class NullTimer:
    def __init__(self):
        self.scheduled = []

    def __call__(self, delay, fn):
        self.scheduled.append((delay, fn))
        return None


class FakeAdapter:
    def __init__(self):
        self.sent: List[str] = []

    def send(self, command: str) -> None:
        self.sent.append(command)

    def is_op(self, chan: str) -> bool:
        return True

    def is_exempt(self, hand, chan=None) -> bool:
        return False


def random_bytes_str(rng: random.Random, max_len: int = 600) -> str:
    n = rng.randint(0, max_len)
    # Mix printable, control bytes, IRC delimiters, NULs, high unicode
    pool = string.printable + "\x00\x01\r\n :!@#" + "\u202e\u0000\ud83d"  # noqa: RUF001
    return "".join(rng.choice(pool) for _ in range(n))


def random_nick(rng: random.Random) -> str:
    n = rng.randint(1, 12)
    return "".join(rng.choice(string.ascii_letters + string.digits + "_-[]") for _ in range(n))


def random_uhost(rng: random.Random) -> str:
    if rng.random() < 0.1:
        return random_bytes_str(rng, 40)  # malformed
    user = "".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(1, 8)))
    host = ".".join(
        "".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(1, 6)))
        for _ in range(rng.randint(1, 4))
    )
    return f"{user}@{host}"


def random_chan(rng: random.Random) -> str:
    if rng.random() < 0.1:
        return random_bytes_str(rng, 30)
    return "#" + "".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(1, 8)))


class TestParserFuzz(unittest.TestCase):
    """parse_irc_line must never raise, no matter the input."""

    def test_parser_never_crashes(self):
        rng = random.Random(SEED)
        for _ in range(ITERS):
            line = random_bytes_str(rng)
            try:
                nick, uhost, cmd, params = parse_irc_line(line)
            except Exception as e:  # noqa: BLE001
                self.fail(f"parse_irc_line crashed on {line!r}: {e!r}")
            # Type invariants
            self.assertIsInstance(nick, str)
            self.assertIsInstance(uhost, str)
            self.assertIsInstance(cmd, str)
            self.assertIsInstance(params, list)

    def test_parser_handles_pathological_lines(self):
        cases = [
            "",
            ":",
            ": ",
            ":!@",
            ":a!u@h",
            ":a!u@h ",
            "PING",
            "PING :",
            ":n!u@h PRIVMSG",
            ":n!u@h PRIVMSG #c",
            ":n!u@h PRIVMSG #c :",
            " : : : :",
            "\x00\x01\r\n",
            ":" + "x" * 10000 + " PRIVMSG #c :hi",
            "PRIVMSG " + "#" + "x" * 5000 + " :hi",
        ]
        for line in cases:
            parse_irc_line(line)  # must not raise

    def test_make_mask_never_crashes(self):
        rng = random.Random(SEED + 1)
        for _ in range(ITERS):
            uhost = random_bytes_str(rng, 80)
            mask = make_mask(uhost)
            self.assertIsInstance(mask, str)
            self.assertTrue(mask.startswith("*!"))


class TestEventFuzz(unittest.TestCase):
    """Random event streams must never crash AntiFlood."""

    def _build(self, **cfg_kwargs):
        cfg = Config(**cfg_kwargs)
        clock = FakeClock()
        timer = NullTimer()
        adapter = FakeAdapter()
        af = AntiFlood(adapter=adapter, config=cfg, clock=clock, timer=timer,
                       start_cleanup=False)
        return af, adapter, clock, timer

    def test_random_event_stream(self):
        rng = random.Random(SEED)
        af, _, clock, _ = self._build()
        events = ["pubmsg", "privmsg", "ctcp", "join", "part", "nick", "chanflood"]
        for _ in range(ITERS):
            ev = rng.choice(events)
            nick = random_nick(rng)
            uhost = random_uhost(rng)
            chan = random_chan(rng)
            text = random_bytes_str(rng, 300)
            try:
                if ev == "pubmsg":
                    af.on_pubmsg(nick, uhost, "", chan, text)
                elif ev == "privmsg":
                    af.on_privmsg(nick, uhost, "", text)
                elif ev == "ctcp":
                    af.on_ctcp(nick, uhost, "", chan, "PING", text)
                elif ev == "join":
                    af.on_join(nick, uhost, "", chan)
                elif ev == "part":
                    af.on_part(nick, uhost, "", chan, text)
                elif ev == "nick":
                    af.on_nick(nick, uhost, "", chan, random_nick(rng))
                else:
                    af.on_pubmsg_chanflood(nick, uhost, "", chan, text)
            except Exception as e:  # noqa: BLE001
                self.fail(f"crash on {ev} nick={nick!r} text={text!r}: {e!r}")
            if rng.random() < 0.1:
                clock.advance(rng.uniform(0, 10))

    def test_outbound_queue_fuzz(self):
        rng = random.Random(SEED + 2)
        af, _, _, _ = self._build()
        for _ in range(ITERS):
            af.queue_msg(
                rng.choice(["privmsg", "notice", "action", "bogus"]),
                random_chan(rng),
                random_bytes_str(rng, 400),
            )


class TestMemoryBounds(unittest.TestCase):
    """Memory must not grow unbounded under flood from many distinct users."""

    def _build(self, cleanup_window: int = 60):
        cfg = Config()
        clock = FakeClock()
        timer = NullTimer()
        af = AntiFlood(adapter=FakeAdapter(), config=cfg, clock=clock,
                       timer=timer, start_cleanup=False)
        return af, clock

    def test_cleanup_caps_state_under_flood(self):
        """10k unique nicks flood, then time passes — cleanup must reclaim."""
        af, clock = self._build()
        for i in range(10_000):
            af.on_pubmsg(f"n{i}", f"u@h{i}", "", "#c", f"hello-{i}")
        # Under LRU cap state is already bounded — no silent unbounded growth.
        self.assertLessEqual(len(af._timestamps), af.config.max_tracked_keys)
        clock.advance(120)  # past cleanup retention window (60s)
        af._cleanup()
        self.assertEqual(len(af._timestamps), 0,
                         "cleanup did not reclaim stale per-nick state")
        self.assertEqual(len(af._repeats), 0)

    def test_repeat_state_bounded_per_user(self):
        """A single nick spamming distinct messages should not grow without bound after window."""
        af, clock = self._build()
        for i in range(10_000):
            af.on_pubmsg("spammer", "u@h", "", "#c", f"distinct-{i}")
        # Within a single window everything is retained — that's expected.
        # But after the repeat window passes, cleanup must drop it all.
        clock.advance(120)
        af._cleanup()
        self.assertEqual(len(af._repeats), 0)

    def test_lru_cap_enforced_under_flood(self):
        """Unique nicks beyond max_tracked_keys must be evicted, not accumulated."""
        from battle_station import AntiFlood, Config
        cfg = Config(max_tracked_keys=1000)
        clock = FakeClock()
        af = AntiFlood(adapter=FakeAdapter(), config=cfg, clock=clock,
                       timer=NullTimer(), start_cleanup=False)
        for i in range(50_000):
            af.on_pubmsg(f"n{i}", f"u@h{i}", "", "#c", "x")
        # Cap is 1000 — state must not exceed it even before cleanup runs.
        self.assertLessEqual(len(af._timestamps), 1000)

    def test_ignore_list_does_not_leak(self):
        af, clock = self._build()
        for i in range(5_000):
            af._add_ignore(f"*!*@h{i}", duration=10)
        clock.advance(60)
        af._cleanup()
        self.assertEqual(len(af.ignore_list), 0)


class TestMemoryUnderFlood(unittest.TestCase):
    """Heavy-flood memory ceilings. Targets Pi Zero 2 W class hardware.

    Budget assumptions: bot should idle well under 10 MB of *its own* allocations
    even when hammered by 100k events from tens of thousands of unique sources.
    """

    # Raise via env var on beefy CI; lower on constrained targets.
    # CPython overhead per tracked key (OrderedDict node + deque + str key) is
    # ~900 bytes. With default caps (5k timestamps + 5k repeats) that's ~9 MiB
    # of legitimate state; budget of 16 MiB catches real leaks without flapping.
    MAX_BYTES = int(os.environ.get("BATTLE_FUZZ_MAX_BYTES", str(16 * 1024 * 1024)))
    N_UNIQUE = int(os.environ.get("BATTLE_FUZZ_N_UNIQUE", "20000"))
    N_EVENTS = int(os.environ.get("BATTLE_FUZZ_N_EVENTS", "100000"))

    def _build(self):
        cfg = Config()  # default caps: max_tracked_keys=5000
        clock = FakeClock()
        af = AntiFlood(adapter=FakeAdapter(), config=cfg, clock=clock,
                       timer=NullTimer(), start_cleanup=False)
        return af, clock

    def test_heavy_flood_memory_bounded(self):
        """100k events from 20k unique clones → allocations stay under budget."""
        af, clock = self._build()
        rng = random.Random(SEED)

        # Warm up — lazy imports etc. — then take the baseline.
        for _ in range(100):
            af.on_pubmsg("warm", "u@h", "", "#c", "x")
        af.reset()
        gc.collect()

        tracemalloc.start()
        snap_before = tracemalloc.take_snapshot()

        for i in range(self.N_EVENTS):
            clone = i % self.N_UNIQUE
            nick = f"n{clone}"
            uhost = f"u@h{clone}"
            # Mix event types to exercise every state dict.
            r = rng.random()
            if r < 0.6:
                af.on_pubmsg(nick, uhost, "", "#c", f"msg-{clone % 10}")
            elif r < 0.75:
                af.on_join(nick, uhost, "", "#c")
            elif r < 0.85:
                af.on_part(nick, uhost, "", "#c", "")
            elif r < 0.92:
                af.on_ctcp(nick, uhost, "", "#c", "PING", "x")
            elif r < 0.97:
                af.on_privmsg(nick, uhost, "", "spam")
            else:
                af.on_pubmsg_chanflood(nick, uhost, "", "#c", "spam")
            if i % 500 == 0:
                clock.advance(0.1)  # keep the window sliding

        gc.collect()
        snap_after = tracemalloc.take_snapshot()
        tracemalloc.stop()

        stats = snap_after.compare_to(snap_before, "filename")
        growth = sum(s.size_diff for s in stats if s.size_diff > 0)

        ts_keys = len(af._timestamps)
        rp_keys = len(af._repeats)
        ig_keys = len(af.ignore_list)

        print(f"\n[memory] events={self.N_EVENTS} unique={self.N_UNIQUE} "
              f"growth={growth/1024:.1f} KiB "
              f"(timestamps={ts_keys} repeats={rp_keys} ignores={ig_keys})")

        # Hard ceiling: caps must hold.
        self.assertLessEqual(ts_keys, af.config.max_tracked_keys)
        self.assertLessEqual(rp_keys, af.config.max_tracked_keys)
        self.assertLessEqual(ig_keys, af.config.max_tracked_ignores)

        # Allocation budget for the bot's own state.
        self.assertLess(
            growth, self.MAX_BYTES,
            f"heap grew {growth/1024/1024:.2f} MiB, budget is "
            f"{self.MAX_BYTES/1024/1024:.2f} MiB — LRU caps may be leaking"
        )

    def test_rss_does_not_blow_up(self):
        """Sanity: process RSS after heavy flood stays within a loose ceiling.

        RSS includes the interpreter, so the budget here is coarse — the point
        is to catch a runaway (hundreds of MB), not to bench-tune.
        """
        af, clock = self._build()
        rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KiB on Linux
        for i in range(50_000):
            af.on_pubmsg(f"n{i}", f"u@h{i}", "", "#c", f"line-{i}")
            af.on_join(f"n{i}", f"u@h{i}", "", "#c")
            if i % 1000 == 0:
                clock.advance(0.5)
        gc.collect()
        rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        delta_mib = (rss_after - rss_before) / 1024
        print(f"\n[rss] delta after 100k events = {delta_mib:.2f} MiB "
              f"(baseline={rss_before/1024:.1f} MiB)")
        # Generous ceiling — Pi Zero 2 W has 512 MiB total; we should be far under.
        self.assertLess(delta_mib, 50.0,
                        f"RSS grew by {delta_mib:.1f} MiB during flood")


class TestConcurrencyFuzz(unittest.TestCase):
    """Many threads hammering AntiFlood must not corrupt state or deadlock."""

    def test_thousand_clients_no_crash(self):
        cfg = Config()
        clock = FakeClock()
        timer = NullTimer()
        af = AntiFlood(adapter=FakeAdapter(), config=cfg, clock=clock,
                       timer=timer, start_cleanup=False)

        N_THREADS = 32
        PER_THREAD = 200
        rng_seed = SEED

        def worker(tid: int):
            rng = random.Random(rng_seed + tid)
            for i in range(PER_THREAD):
                nick = f"u{tid}_{i % 50}"
                uhost = f"u@h{tid}"
                chan = "#c" if rng.random() < 0.7 else f"#c{tid % 4}"
                af.on_pubmsg(nick, uhost, "", chan, rng.choice(["a", "b", "c"]))
                if rng.random() < 0.3:
                    af.on_join(nick, uhost, "", chan)
                if rng.random() < 0.1:
                    af.on_part(nick, uhost, "", chan, "")
                if rng.random() < 0.05:
                    af.queue_msg("privmsg", chan, "reply")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(N_THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            self.assertFalse(t.is_alive(), "worker thread hung — possible deadlock")

        # State should be self-consistent: no None values, no torn entries
        for key, ts in af._timestamps.items():
            self.assertIsInstance(ts, deque)
            for t in ts:
                self.assertIsInstance(t, float)


if __name__ == "__main__":
    unittest.main(verbosity=2)
