#!/usr/bin/env python3
"""Unit tests for battle_station.py."""

import threading
import unittest
from typing import Callable, List, Tuple

from battle_station import AntiFlood, Config, make_mask, parse_irc_line


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTimer:
    """Captures scheduled callbacks instead of starting real threads."""

    def __init__(self):
        self.scheduled: List[Tuple[float, Callable[[], None]]] = []

    def __call__(self, delay: float, fn: Callable[[], None]):
        self.scheduled.append((delay, fn))
        return None

    def fire_all(self) -> None:
        pending = list(self.scheduled)
        self.scheduled.clear()
        for _, fn in pending:
            fn()


class FakeAdapter:
    def __init__(self, op: bool = True, exempt: bool = False):
        self.sent: List[str] = []
        self._op = op
        self._exempt = exempt

    def send(self, command: str) -> None:
        self.sent.append(command)

    def is_op(self, chan: str) -> bool:
        return self._op

    def is_exempt(self, hand: str, chan=None) -> bool:
        return self._exempt


def build(**kwargs):
    clock = kwargs.pop("clock", FakeClock())
    timer = kwargs.pop("timer", FakeTimer())
    adapter = kwargs.pop("adapter", FakeAdapter())
    config = kwargs.pop("config", Config())
    af = AntiFlood(adapter=adapter, config=config, clock=clock, timer=timer, start_cleanup=False)
    return af, adapter, clock, timer


class TestHelpers(unittest.TestCase):
    def test_make_mask(self):
        self.assertEqual(make_mask("user@host.example.com"), "*!*@host.example.com")
        self.assertEqual(make_mask("justuser"), "*!justuser")

    def test_parse_privmsg_channel(self):
        nick, uhost, cmd, params = parse_irc_line(":alice!u@h PRIVMSG #chan :hello world")
        self.assertEqual((nick, uhost, cmd), ("alice", "u@h", "PRIVMSG"))
        self.assertEqual(params, ["#chan", "hello world"])

    def test_parse_join_with_colon_prefix(self):
        nick, uhost, cmd, params = parse_irc_line(":alice!u@h JOIN :#chan")
        self.assertEqual(cmd, "JOIN")
        self.assertEqual(params, ["#chan"])  # colon-prefix stripped

    def test_parse_join_no_colon(self):
        nick, uhost, cmd, params = parse_irc_line(":alice!u@h JOIN #chan")
        self.assertEqual(params, ["#chan"])

    def test_parse_ctcp_text(self):
        # CTCP PING payload arrives as trailing param with \x01 markers
        nick, uhost, cmd, params = parse_irc_line(":alice!u@h PRIVMSG bob :\x01PING 12345\x01")
        self.assertEqual(params[0], "bob")
        self.assertEqual(params[1], "\x01PING 12345\x01")

    def test_parse_ping(self):
        _, _, cmd, params = parse_irc_line("PING :server.example")
        self.assertEqual(cmd, "PING")
        self.assertEqual(params, ["server.example"])

    def test_parse_part_with_reason(self):
        _, _, cmd, params = parse_irc_line(":a!u@h PART #chan :bye")
        self.assertEqual((cmd, params), ("PART", ["#chan", "bye"]))


class TestFloodDetection(unittest.TestCase):
    def test_message_flood(self):
        af, adapter, _, _ = build()
        for i in range(4):
            self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", f"m{i}"))
        self.assertTrue(af.on_pubmsg("n", "u@h", "", "#c", "m4"))

    def test_no_false_positive_under_limit(self):
        af, adapter, _, _ = build()
        for i in range(4):
            self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", f"m{i}"))
        self.assertEqual(adapter.sent, [])

    def test_sliding_window_expires(self):
        af, _, clock, _ = build()
        for i in range(4):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        clock.advance(9)  # past msg_time_window=8
        self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", "later"))

    def test_repeat_flood(self):
        af, _, _, _ = build()
        for _ in range(3):
            self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", "same"))
        self.assertTrue(af.on_pubmsg("n", "u@h", "", "#c", "same"))

    def test_ctcp_flood(self):
        af, _, _, _ = build()
        for _ in range(3):
            self.assertFalse(af.on_ctcp("n", "u@h", "", "#c", "PING", "x"))
        self.assertTrue(af.on_ctcp("n", "u@h", "", "#c", "PING", "x"))

    def test_ctcp_oversized_payload(self):
        af, _, _, _ = build()
        self.assertTrue(af.on_ctcp("n", "u@h", "", "#c", "PING", "x" * 200))

    def test_join_flood(self):
        af, _, _, _ = build()
        for _ in range(5):
            self.assertFalse(af.on_join("n", "u@h", "", "#c"))
        self.assertTrue(af.on_join("n", "u@h", "", "#c"))

    def test_nick_flood(self):
        af, _, _, _ = build()
        for i in range(3):
            self.assertFalse(af.on_nick("n", "u@h", "", "#c", f"new{i}"))
        self.assertTrue(af.on_nick("n", "u@h", "", "#c", "new3"))

    def test_privmsg_flood_auto_ignores(self):
        af, _, _, _ = build()
        for _ in range(4):
            af.on_privmsg("n", "u@h", "", "hi")
        self.assertTrue(af.on_privmsg("n", "u@h", "", "hi"))
        # Mask should now be in ignore list
        self.assertIn(make_mask("u@h"), af.ignore_list)
        # Subsequent messages should be short-circuited by _is_ignored
        self.assertFalse(af.on_privmsg("n", "u@h", "", "hi"))

    def test_channel_flood_sets_moderated(self):
        af, adapter, _, timer = build()
        for i in range(11):
            af.on_pubmsg_chanflood(f"u{i}", "u@h", "", "#c", "spam")
        self.assertIn("MODE #c +m", adapter.sent)
        self.assertEqual(len(timer.scheduled), 1)
        self.assertEqual(timer.scheduled[0][0], 30.0)

    def test_exempt_users_bypass(self):
        af, _, _, _ = build(adapter=FakeAdapter(exempt=True))
        for i in range(20):
            self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", f"m{i}"))

    def test_ignored_user_skipped(self):
        af, _, clock, _ = build()
        af.ignore_list[make_mask("u@h")] = clock.now + 100
        for i in range(10):
            self.assertFalse(af.on_pubmsg("n", "u@h", "", "#c", f"m{i}"))


class TestActions(unittest.TestCase):
    def test_kick_action(self):
        cfg = Config(action="kick")
        af, adapter, _, _ = build(config=cfg)
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        self.assertIn("KICK #c n :Flood detected: message flood (4 msgs in 8s)", adapter.sent)

    def test_ban_action_schedules_unban_with_correct_delay(self):
        """Regression: Timer delay must be ban_time seconds, not ban_time/1000."""
        cfg = Config(action="ban", ban_time=300)
        af, adapter, _, timer = build(config=cfg)
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        self.assertIn("MODE #c +b *!*@h", adapter.sent)
        self.assertEqual(len(timer.scheduled), 1)
        self.assertEqual(timer.scheduled[0][0], 300.0)  # seconds, not 0.3

    def test_ban_unban_fires(self):
        cfg = Config(action="ban", ban_time=300)
        af, adapter, _, timer = build(config=cfg)
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        timer.fire_all()
        self.assertIn("MODE #c -b *!*@h", adapter.sent)

    def test_kickban_sends_both(self):
        cfg = Config(action="kickban")
        af, adapter, _, _ = build(config=cfg)
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        self.assertTrue(any(s.startswith("MODE #c +b") for s in adapter.sent))
        self.assertTrue(any(s.startswith("KICK #c n") for s in adapter.sent))

    def test_ignore_action(self):
        cfg = Config(action="ignore")
        af, _, clock, _ = build(config=cfg)
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        mask = make_mask("u@h")
        self.assertIn(mask, af.ignore_list)
        self.assertGreater(af.ignore_list[mask], clock.now)

    def test_ban_skipped_when_not_op(self):
        cfg = Config(action="ban")
        af, adapter, _, timer = build(config=cfg, adapter=FakeAdapter(op=False))
        for i in range(5):
            af.on_pubmsg("n", "u@h", "", "#c", f"m{i}")
        self.assertFalse(any(s.startswith("MODE") for s in adapter.sent))
        self.assertEqual(timer.scheduled, [])

    def test_part_flood_bans_with_correct_delay(self):
        cfg = Config(ban_time=300)
        af, adapter, _, timer = build(config=cfg)
        for _ in range(5):
            af.on_part("n", "u@h", "", "#c", "")
        self.assertTrue(af.on_part("n", "u@h", "", "#c", ""))
        self.assertIn("MODE #c +b *!*@h", adapter.sent)
        self.assertEqual(timer.scheduled[0][0], 300.0)


class TestRateLimit(unittest.TestCase):
    def test_burst_sends_immediately(self):
        cfg = Config(out_burst_max=5, out_queue_speed_ms=2200)
        af, adapter, _, _ = build(config=cfg)
        for i in range(5):
            af.say("#c", f"m{i}")
        self.assertEqual(len(adapter.sent), 5)

    def test_over_burst_queues(self):
        cfg = Config(out_burst_max=5, out_queue_speed_ms=2200)
        af, adapter, _, timer = build(config=cfg)
        for i in range(7):
            af.say("#c", f"m{i}")
        self.assertEqual(len(adapter.sent), 5)
        self.assertEqual(len(timer.scheduled), 1)
        self.assertEqual(timer.scheduled[0][0], 2.2)

    def test_drain_fires_queued_messages_in_order(self):
        cfg = Config(out_burst_max=2, out_queue_speed_ms=2200)
        af, adapter, clock, timer = build(config=cfg)
        for i in range(4):
            af.say("#c", f"m{i}")
        # 2 sent, 2 queued, 1 timer scheduled
        self.assertEqual(len(adapter.sent), 2)
        clock.advance(3)
        timer.fire_all()  # fires drain -> sends m2, schedules next
        clock.advance(3)
        timer.fire_all()  # fires drain -> sends m3
        self.assertEqual(adapter.sent, [
            "PRIVMSG #c :m0", "PRIVMSG #c :m1",
            "PRIVMSG #c :m2", "PRIVMSG #c :m3",
        ])

    def test_burst_resets_after_idle(self):
        cfg = Config(out_burst_max=3, out_queue_speed_ms=1000)
        af, adapter, clock, _ = build(config=cfg)
        for i in range(3):
            af.say("#c", f"m{i}")
        clock.advance(5)  # past out_queue_speed
        af.say("#c", "later")
        self.assertEqual(len(adapter.sent), 4)


class TestCleanup(unittest.TestCase):
    def test_cleanup_prunes_old_timestamps(self):
        af, _, clock, _ = build()
        af.on_pubmsg("n", "u@h", "", "#c", "m")
        self.assertEqual(len(af._timestamps), 1)
        clock.advance(120)
        af._cleanup()
        self.assertEqual(len(af._timestamps), 0)

    def test_cleanup_purges_expired_ignores(self):
        af, _, clock, _ = build()
        af.ignore_list["mask1"] = clock.now + 10
        af.ignore_list["mask2"] = clock.now - 5  # already expired
        af._cleanup()
        self.assertIn("mask1", af.ignore_list)
        self.assertNotIn("mask2", af.ignore_list)

    def test_reset_clears_everything(self):
        af, _, _, _ = build()
        af.on_pubmsg("n", "u@h", "", "#c", "m")
        af.ignore_list["mask"] = 9999
        af.reset()
        self.assertEqual(af._timestamps, {})
        self.assertEqual(af._repeats, {})
        self.assertEqual(af.ignore_list, {})


class TestIsIgnored(unittest.TestCase):
    def test_expired_entry_removed_on_check(self):
        af, _, clock, _ = build()
        mask = make_mask("u@h")
        af.ignore_list[mask] = clock.now - 1
        self.assertFalse(af._is_ignored("u@h"))
        self.assertNotIn(mask, af.ignore_list)

    def test_active_entry_blocks(self):
        af, _, clock, _ = build()
        af.ignore_list[make_mask("u@h")] = clock.now + 10
        self.assertTrue(af._is_ignored("u@h"))


class TestThreadSafety(unittest.TestCase):
    def test_concurrent_pubmsg_does_not_crash(self):
        af, _, _, _ = build()

        def hammer(nick: str):
            for i in range(100):
                af.on_pubmsg(nick, "u@h", "", "#c", f"m{i}")

        threads = [threading.Thread(target=hammer, args=(f"u{i}",)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()


class TestStatus(unittest.TestCase):
    def test_status_returns_expected_keys(self):
        af, _, _, _ = build()
        status = af.get_status()
        for key in ("message_flood", "ctcp_flood", "join_part_flood",
                    "nick_flood", "repeat_flood", "action",
                    "ignore_duration", "ban_time"):
            self.assertIn(key, status)


if __name__ == "__main__":
    unittest.main(verbosity=2)
