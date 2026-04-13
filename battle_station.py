#!/usr/bin/env python3
"""battle_station.py - IRC anti-flood module (Python port of antiflood.tcl).

Python idioms used in this file
-------------------------------
- `class Foo(Protocol):` defines a structural interface. Any object with
  matching methods satisfies it; there is no `implements` keyword.
- `@dataclass class Config:` auto-generates a constructor from the fields
  declared below it, using each field's default if one is provided.
- `Optional[X]` means "X or None". `Dict[K, V]`, `List[X]`, `Deque[X]` are
  typed collections; `Deque` is a double-ended queue with O(1) push/pop
  on both ends.
- `Callable[[ArgTypes...], ReturnType]` is the type of a function value.
- Names starting with `_` are private by convention (not enforced).
- `with some_lock:` acquires the lock on entry and releases it when the
  block exits, even if an exception is raised.
- `from __future__ import annotations` makes all type hints lazy strings
  so they don't need to be evaluated at import time.
- Method bodies written as `...` are placeholders — the three dots are a
  literal token meaning "no implementation".
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional, Protocol, Tuple

log = logging.getLogger("battle_station")


# Structural interface. Any object that defines these three methods satisfies
# `IRCAdapter` — no explicit `implements` declaration needed.
class IRCAdapter(Protocol):
    def send(self, command: str) -> None: ...
    def is_op(self, chan: str) -> bool: ...
    def is_exempt(self, hand: str, chan: Optional[str] = None) -> bool: ...


# @dataclass auto-generates a constructor from the typed fields below.
# `Config()` uses all defaults; `Config(msg_max_count=6)` overrides only that one.
@dataclass
class Config:
    # Per-nick message flood (mirrors irssi flood_timecheck / flood_max_msgs)
    msg_max_count: int = 4          # max messages allowed in window
    msg_time_window: int = 8        # sliding window, seconds

    # CTCP flood
    ctcp_max_count: int = 3         # max CTCP requests in window
    ctcp_time_window: int = 10      # sliding window, seconds
    ctcp_max_payload: int = 100     # drop CTCP whose payload exceeds N bytes (irssi PING kludge)

    # Join/part flood, per (nick, channel)
    jp_max_count: int = 5           # max join+part events in window
    jp_time_window: int = 15        # sliding window, seconds

    # Nick-change flood
    nick_max_count: int = 3         # max nick changes in window
    nick_time_window: int = 10      # sliding window, seconds

    # Repeat flood (same message repeated)
    repeat_max_count: int = 3       # max identical messages in window
    repeat_time_window: int = 30    # sliding window, seconds

    # Auto-ignore / enforcement
    ignore_duration: int = 300      # seconds to keep an auto-ignore active
    action: str = "kickban"         # one of: "ignore", "kick", "ban", "kickban"
    ban_time: int = 300             # seconds until a ban is automatically removed

    # Outbound rate limiting (mirrors irssi cmd_queue_speed)
    out_queue_speed_ms: int = 2200  # minimum ms between outbound messages once throttled
    out_burst_max: int = 5          # messages sent back-to-back before throttling kicks in

    # Housekeeping
    cleanup_interval_s: int = 5     # how often the cleanup thread prunes stale state

    # Channel-wide flood (sets +m temporarily when many users flood at once)
    chan_flood_max: int = 10        # messages from anyone within chan_flood_window before +m
    chan_flood_window: int = 5      # sliding window, seconds
    chan_moderated_time: int = 30   # seconds to keep +m set before removing

    # Memory caps (prevents OOM under adversarial flood from many unique sources)
    max_tracked_keys: int = 5000    # cap on per-(nick,chan) state dicts; LRU-evicted
    max_tracked_ignores: int = 5000 # cap on active auto-ignore entries


# Type alias for a "schedule a callback" function: takes a delay in seconds
# and a zero-argument callback, returns anything. Tests inject a fake version
# that records calls instead of actually sleeping.
TimerFn = Callable[[float, Callable[[], None]], object]


def _default_timer(delay: float, fn: Callable[[], None]) -> threading.Timer:
    # threading.Timer runs `fn` once after `delay` seconds in a background
    # thread. `daemon = True` means the process can exit without waiting
    # for this thread to finish.
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t


def make_mask(uhost: str) -> str:
    """Build a *!*@host mask from user@host (or *!uhost if no @)."""
    parts = uhost.split("@", 1)
    if len(parts) == 2:
        return f"*!*@{parts[1]}"
    return f"*!{uhost}"


def parse_irc_line(line: str) -> Tuple[str, str, str, List[str]]:
    """Parse an IRC line into (nick, uhost, command, params).

    Handles the trailing `:` parameter per RFC 2812.
    """
    nick = uhost = ""
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
        if "!" in prefix:
            nick, uhost = prefix.split("!", 1)
        else:
            nick = prefix
    if " :" in line:
        head, trailing = line.split(" :", 1)
        tokens = head.split()
        params = tokens[1:] + [trailing]
    else:
        tokens = line.split()
        params = tokens[1:]
    command = tokens[0] if tokens else ""
    return nick, uhost, command, params


class AntiFlood:
    """Flood detection and outbound rate limiting.

    Callbacks to the IRC layer go through `adapter` (IRCAdapter protocol):
    send(), is_op(), is_exempt(). Adapter methods are never invoked while
    the internal lock is held.
    """

    # __init__ is the constructor. `self` is the instance being built; every
    # method takes `self` as its first parameter (Python doesn't pass it
    # implicitly like some other languages do).
    def __init__(
        self,
        adapter: IRCAdapter,
        config: Optional[Config] = None,
        clock: Callable[[], float] = time.monotonic,
        timer: TimerFn = _default_timer,
        logger: Optional[logging.Logger] = None,
        start_cleanup: bool = True,
    ):
        self.adapter = adapter
        # `x or y` returns y when x is None/empty — a common shorthand
        # for "use x if given, otherwise fall back to y".
        self.config = config or Config()
        self._clock = clock
        self._timer = timer
        self.log = logger or log

        # OrderedDict keeps insertion order and supports move_to_end() /
        # popitem(last=False), which together give us LRU eviction: touched
        # keys move to the back, the oldest (front) is dropped when we're
        # over the cap. Per-key deques are bounded at max_count+1 so the
        # flood check stays O(1) on the hot path.
        # The quoted type annotations (in "...") are strings because these
        # generic forms aren't subscriptable at runtime on older Pythons.
        self._timestamps: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._repeats: "OrderedDict[str, Deque[Tuple[float, int]]]" = OrderedDict()
        self.ignore_list: "OrderedDict[str, float]" = OrderedDict()

        self._out_queue: Deque[Tuple[str, str, str]] = deque()
        self._out_count = 0
        self._out_last_ms: float = 0.0

        # RLock is a reentrant mutex: the same thread can acquire it
        # multiple times without deadlocking itself.
        self._lock = threading.RLock()
        # Event is a one-shot flag with a built-in wait(timeout) method —
        # used here to signal the cleanup thread to stop.
        self._stop = threading.Event()
        self._cleanup_thread: Optional[threading.Thread] = None
        if start_cleanup:
            # Background thread that won't block process exit (daemon=True).
            self._cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True)
            self._cleanup_thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._cleanup_thread:
            self._cleanup_thread.join(timeout=1)

    # -- flood checks (pure state mutations; no adapter calls) --

    def _evict_if_over_cap(self, od: "OrderedDict") -> None:
        cap = self.config.max_tracked_keys
        # len check is O(1); popitem(last=False) is O(1). Runs at most once per insert.
        while len(od) > cap:
            od.popitem(last=False)

    def _check_flood(self, key: str, category: str, max_count: int, window: int) -> bool:
        # f"{category},{key}" is an f-string — values in {...} are inlined.
        idx = f"{category},{key}"
        now = self._clock()
        cutoff = now - window
        # `with self._lock:` acquires the lock here and releases it
        # automatically when the block ends, even on exception.
        with self._lock:
            dq = self._timestamps.get(idx)
            if dq is None:
                # maxlen bounds per-key memory; older entries auto-evict.
                dq = deque(maxlen=max_count + 1)
                self._timestamps[idx] = dq
                self._evict_if_over_cap(self._timestamps)
            else:
                self._timestamps.move_to_end(idx)
            while dq and dq[0] <= cutoff:
                dq.popleft()
            dq.append(now)
            return len(dq) > max_count

    def _check_repeat(self, nick: str, chan: str, text: str) -> bool:
        idx = f"{nick},{chan}"
        now = self._clock()
        window = self.config.repeat_time_window
        # Store hash(text) instead of the full message — caps per-entry memory at 8 bytes
        # vs. potentially 512 bytes per IRC line. Collisions would cause a false-positive
        # repeat detection, which is benign (and Python's 64-bit str hash makes them rare).
        h = hash(text)
        with self._lock:
            dq = self._repeats.get(idx)
            if dq is None:
                dq = deque(maxlen=self.config.repeat_max_count * 4 + 4)
                self._repeats[idx] = dq
                self._evict_if_over_cap(self._repeats)
            else:
                self._repeats.move_to_end(idx)
            while dq and dq[0][0] <= now - window:
                dq.popleft()
            dq.append((now, h))
            matches = 0
            for _, mh in dq:
                if mh == h:
                    matches += 1
            return matches > self.config.repeat_max_count

    def _is_ignored(self, uhost: str) -> bool:
        mask = make_mask(uhost)
        now = self._clock()
        with self._lock:
            exp = self.ignore_list.get(mask)
            if exp is None:
                return False
            if exp <= now:
                del self.ignore_list[mask]
                return False
            return True

    def _add_ignore(self, mask: str, duration: int) -> None:
        with self._lock:
            self.ignore_list[mask] = self._clock() + duration
            self.ignore_list.move_to_end(mask)
            cap = self.config.max_tracked_ignores
            while len(self.ignore_list) > cap:
                self.ignore_list.popitem(last=False)

    # -- actions (adapter calls, lock not held) --

    def _take_action(self, nick: str, uhost: str, chan: str, reason: str) -> None:
        mask = make_mask(uhost)
        action = self.config.action
        self.log.info("%s from %s (%s) on %s - action: %s", reason, nick, uhost, chan, action)

        if action == "ignore":
            self._add_ignore(mask, self.config.ignore_duration)
            return
        if action in ("ban", "kickban"):
            if self.adapter.is_op(chan):
                self.adapter.send(f"MODE {chan} +b {mask}")
                self._timer(float(self.config.ban_time), lambda: self._remove_ban(chan, mask))
        if action in ("kick", "kickban"):
            self.adapter.send(f"KICK {chan} {nick} :Flood detected: {reason}")

    def _remove_ban(self, chan: str, mask: str) -> None:
        if self.adapter.is_op(chan):
            self.adapter.send(f"MODE {chan} -b {mask}")
            self.log.info("removed ban %s on %s", mask, chan)

    def _unset_moderated(self, chan: str) -> None:
        if self.adapter.is_op(chan):
            self.adapter.send(f"MODE {chan} -m")
            self.log.info("removed +m on %s", chan)

    # -- event handlers --

    def on_pubmsg(self, nick: str, uhost: str, hand: str, chan: str, text: str) -> bool:
        if self.adapter.is_exempt(hand, chan) or self._is_ignored(uhost):
            return False
        c = self.config
        if self._check_flood(f"{nick},{chan}", "msg", c.msg_max_count, c.msg_time_window):
            self._take_action(nick, uhost, chan,
                              f"message flood ({c.msg_max_count} msgs in {c.msg_time_window}s)")
            return True
        if self._check_repeat(nick, chan, text):
            self._take_action(nick, uhost, chan, "repeat flood")
            return True
        return False

    def on_privmsg(self, nick: str, uhost: str, hand: str, text: str) -> bool:
        if self.adapter.is_exempt(hand) or self._is_ignored(uhost):
            return False
        c = self.config
        if self._check_flood(f"{nick},priv", "msg", c.msg_max_count, c.msg_time_window):
            self._add_ignore(make_mask(uhost), c.ignore_duration)
            self.log.info("private msg flood from %s (%s) - ignored", nick, uhost)
            return True
        return False

    def on_ctcp(self, nick: str, uhost: str, hand: str, dest: str, keyword: str, text: str) -> bool:
        if self.adapter.is_exempt(hand):
            return False
        c = self.config
        if len(text) > c.ctcp_max_payload:
            self.log.info("dropped oversized CTCP %s from %s (%d bytes)", keyword, nick, len(text))
            return True
        if self._check_flood(nick, "ctcp", c.ctcp_max_count, c.ctcp_time_window):
            self._add_ignore(make_mask(uhost), c.ignore_duration)
            self.log.info("CTCP flood from %s (%s) - ignored", nick, uhost)
            return True
        return False

    def on_join(self, nick: str, uhost: str, hand: str, chan: str) -> bool:
        if self.adapter.is_exempt(hand, chan):
            return False
        c = self.config
        if self._check_flood(f"{nick},{chan}", "joinpart", c.jp_max_count, c.jp_time_window):
            self._take_action(nick, uhost, chan, "join/part flood")
            return True
        return False

    def on_part(self, nick: str, uhost: str, hand: str, chan: str, text: str) -> bool:
        if self.adapter.is_exempt(hand, chan):
            return False
        c = self.config
        if self._check_flood(f"{nick},{chan}", "joinpart", c.jp_max_count, c.jp_time_window):
            if self.adapter.is_op(chan):
                mask = make_mask(uhost)
                self.adapter.send(f"MODE {chan} +b {mask}")
                self._timer(float(c.ban_time), lambda: self._remove_ban(chan, mask))
                self.log.info("join/part flood from %s (%s) on %s - banned", nick, uhost, chan)
            return True
        return False

    def on_nick(self, nick: str, uhost: str, hand: str, chan: str, newnick: str) -> bool:
        if self.adapter.is_exempt(hand, chan):
            return False
        c = self.config
        if self._check_flood(f"{nick},{chan}", "nick", c.nick_max_count, c.nick_time_window):
            self._take_action(newnick, uhost, chan, "nick-change flood")
            return True
        return False

    def on_pubmsg_chanflood(self, nick: str, uhost: str, hand: str, chan: str, text: str) -> bool:
        if self.adapter.is_exempt(hand, chan):
            return False
        c = self.config
        idx = f"chanflood,{chan}"
        now = self._clock()
        cutoff = now - c.chan_flood_window
        trigger = False
        with self._lock:
            dq = self._timestamps.get(idx)
            if dq is None:
                dq = deque(maxlen=c.chan_flood_max + 1)
                self._timestamps[idx] = dq
                self._evict_if_over_cap(self._timestamps)
            else:
                self._timestamps.move_to_end(idx)
            while dq and dq[0] <= cutoff:
                dq.popleft()
            dq.append(now)
            if len(dq) > c.chan_flood_max:
                trigger = True
                dq.clear()
        if trigger and self.adapter.is_op(chan):
            self.log.info("channel flood on %s - setting +m", chan)
            self.adapter.send(f"MODE {chan} +m")
            self._timer(float(c.chan_moderated_time), lambda: self._unset_moderated(chan))
        return False

    # -- outbound rate limiting --

    # Outbound messages are rate-limited to avoid the bot itself being
    # kicked by the server for flooding. Up to `out_burst_max` messages go
    # out immediately; further ones are queued and drained on a timer.
    def queue_msg(self, msg_type: str, target: str, text: str) -> None:
        speed = self.config.out_queue_speed_ms
        now_ms = self._clock() * 1000
        send_now = False
        schedule_drain = False
        with self._lock:
            if now_ms - self._out_last_ms > speed:
                self._out_count = 0
            if self._out_count < self.config.out_burst_max:
                self._out_count += 1
                self._out_last_ms = now_ms
                send_now = True
            else:
                self._out_queue.append((msg_type, target, text))
                schedule_drain = len(self._out_queue) == 1
        if send_now:
            self._send_out(msg_type, target, text)
        if schedule_drain:
            self._timer(speed / 1000.0, self._drain_queue)

    def _send_out(self, msg_type: str, target: str, text: str) -> None:
        if msg_type == "privmsg":
            self.adapter.send(f"PRIVMSG {target} :{text}")
        elif msg_type == "notice":
            self.adapter.send(f"NOTICE {target} :{text}")
        elif msg_type == "action":
            self.adapter.send(f"PRIVMSG {target} :\x01ACTION {text}\x01")

    def _drain_queue(self) -> None:
        with self._lock:
            if not self._out_queue:
                return
            item = self._out_queue.popleft()
            self._out_last_ms = self._clock() * 1000
            more = bool(self._out_queue)
        self._send_out(*item)
        if more:
            self._timer(self.config.out_queue_speed_ms / 1000.0, self._drain_queue)

    def say(self, chan: str, text: str) -> None:
        self.queue_msg("privmsg", chan, text)

    def notice(self, target: str, text: str) -> None:
        self.queue_msg("notice", target, text)

    # -- housekeeping --

    def _cleanup_loop(self) -> None:
        while not self._stop.wait(self.config.cleanup_interval_s):
            self._cleanup()

    def _cleanup(self) -> None:
        now = self._clock()
        cutoff = now - 60
        with self._lock:
            for key in list(self._timestamps):
                dq = self._timestamps[key]
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                if not dq:
                    del self._timestamps[key]
            for key in list(self._repeats):
                dq = self._repeats[key]
                while dq and dq[0][0] <= cutoff:
                    dq.popleft()
                if not dq:
                    del self._repeats[key]
            for mask in list(self.ignore_list):
                if self.ignore_list[mask] <= now:
                    del self.ignore_list[mask]

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()
            self._repeats.clear()
            self.ignore_list.clear()

    def get_status(self) -> Dict[str, str]:
        c = self.config
        return {
            "message_flood": f"{c.msg_max_count} msgs / {c.msg_time_window}s",
            "ctcp_flood": f"{c.ctcp_max_count} msgs / {c.ctcp_time_window}s",
            "join_part_flood": f"{c.jp_max_count} events / {c.jp_time_window}s",
            "nick_flood": f"{c.nick_max_count} changes / {c.nick_time_window}s",
            "repeat_flood": f"{c.repeat_max_count} msgs / {c.repeat_time_window}s",
            "action": c.action,
            "ignore_duration": f"{c.ignore_duration}s",
            "ban_time": f"{c.ban_time}s",
        }


# ---------------------------------------------------------------------------
# Example IRC client
# ---------------------------------------------------------------------------
# `if __name__ == "__main__":` is Python's "main function" idiom. The block
# below runs only when this file is executed directly (e.g. `python3
# battle_station.py ...`), not when it's imported as a library by another
# module (e.g. by the test files).
if __name__ == "__main__":
    import socket
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    class SimpleIRCClient:
        def __init__(self, server: str, port: int, nick: str, channels: List[str],
                     password: Optional[str] = None):
            self.server = server
            self.port = port
            self.nick = nick
            self.channels = channels
            self.password = password
            self.socket: Optional[socket.socket] = None
            self.antiflood = AntiFlood(adapter=self)

        # IRCAdapter protocol
        def send(self, command: str) -> None:
            if self.socket:
                self.socket.sendall((command + "\r\n").encode())
                print(f"-> {command}")

        def is_op(self, chan: str) -> bool:
            return True  # TODO: track channel modes

        def is_exempt(self, hand: str, chan: Optional[str] = None) -> bool:
            return False

        def connect(self) -> None:
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.connect((self.server, self.port))
            self.send(f"NICK {self.nick}")
            self.send(f"USER {self.nick} 0 * :{self.nick}")

        def run(self) -> None:
            delay = 10
            attempts = 5
            while attempts > 0:
                try:
                    self.connect()
                    buf = ""
                    while True:
                        data = self.socket.recv(4096).decode(errors="replace")
                        if not data:
                            break
                        buf += data
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            self.handle_line(line.strip())
                except (ConnectionError, OSError) as e:
                    log.warning("connection error: %s", e)
                attempts -= 1
                if attempts > 0:
                    time.sleep(delay)
                    delay = min(delay * 2, 60)

        def handle_line(self, line: str) -> None:
            if not line:
                return
            print(f"<- {line}")
            nick, uhost, command, params = parse_irc_line(line)
            if command == "PING":
                self.send(f"PONG :{params[0] if params else ''}")
                return
            if command == "001":
                if self.password:
                    self.send(f"PRIVMSG NickServ :IDENTIFY {self.password}")
                for channel in self.channels:
                    self.send(f"JOIN {channel}")
                return
            if command == "PRIVMSG" and len(params) >= 2:
                target, text = params[0], params[1]
                if text.startswith("\x01") and text.endswith("\x01") and len(text) >= 2:
                    inner = text[1:-1]
                    keyword, _, ctcp_text = inner.partition(" ")
                    self.antiflood.on_ctcp(nick, uhost, "", target, keyword, ctcp_text)
                elif target.startswith("#"):
                    self.antiflood.on_pubmsg(nick, uhost, "", target, text)
                    self.antiflood.on_pubmsg_chanflood(nick, uhost, "", target, text)
                else:
                    self.antiflood.on_privmsg(nick, uhost, "", text)
            elif command == "JOIN" and params:
                self.antiflood.on_join(nick, uhost, "", params[0])
            elif command == "PART" and params:
                text = params[1] if len(params) > 1 else ""
                self.antiflood.on_part(nick, uhost, "", params[0], text)
            elif command == "NICK" and params:
                if self.channels:
                    self.antiflood.on_nick(nick, uhost, "", self.channels[0], params[0])

    import argparse
    import os

    parser = argparse.ArgumentParser(description="IRC anti-flood bot")
    parser.add_argument("--server", required=True, help="IRC server hostname")
    parser.add_argument("--port", type=int, default=6667, help="IRC server port")
    parser.add_argument("--nick", required=True, help="Bot nickname")
    parser.add_argument("--channel", action="append", required=True,
                        dest="channels", help="Channel to join (repeatable)")
    parser.add_argument("--password", default=os.environ.get("IRC_PASSWORD"),
                        help="NickServ password (or set IRC_PASSWORD env var)")
    args = parser.parse_args()

    client = SimpleIRCClient(
        server=args.server,
        port=args.port,
        nick=args.nick,
        channels=args.channels,
        password=args.password,
    )
    client.run()
