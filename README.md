# IRC Anti-Flood Bot

A Python IRC anti-flood module, ported from `antiflood.tcl` and inspired by irssi 1.4.5's flood protection.

## Features

- **Message flood detection** — sliding window per (nick, channel)
- **Repeat flood detection** — identical messages over a longer window
- **CTCP flood protection** — rate limit plus payload size cap
- **Join/part flood detection** — per (nick, channel)
- **Nick-change flood detection**
- **Channel-wide flood protection** — temporary `+m` when many users flood at once
- **Auto-ignore with timed expiry**
- **Outbound rate limiting** — burst + queued drain, mirrors irssi's command queue
- **Configurable enforcement** — `ignore`, `kick`, `ban`, or `kickban`
- **Injectable clock and timer** — deterministic, fast tests
- **Thread-safe** — lock never held across adapter callbacks

## Installation

```bash
git clone <repo-url>
cd irc-antiflood-bot
# No runtime dependencies. Python 3.8+ required.
python3 -m pip install -r requirements.txt
```

## Usage

### As a standalone IRC bot

```bash
python3 antiflood.py <server> <port> <nickname> <channel1> [<channel2> ...]

# Example:
python3 antiflood.py irc.libera.chat 6667 MyBot '#mychannel'
```

### As a module in your IRC client

The module talks to your IRC layer through an `IRCAdapter` protocol. Provide an object with three methods:

```python
from typing import Optional
from antiflood import AntiFlood, Config

class MyAdapter:
    def send(self, command: str) -> None:
        """Send a raw IRC line (no trailing \r\n needed in the string)."""
        ...

    def is_op(self, chan: str) -> bool:
        """Return True if the bot currently has ops on `chan`."""
        ...

    def is_exempt(self, hand: str, chan: Optional[str] = None) -> bool:
        """Return True if a user should be skipped entirely."""
        return False


adapter = MyAdapter()
af = AntiFlood(adapter, config=Config(msg_max_count=5, action="kickban"))

# Wire up your IRC event loop:
af.on_pubmsg(nick, uhost, hand, chan, text)
af.on_pubmsg_chanflood(nick, uhost, hand, chan, text)
af.on_privmsg(nick, uhost, hand, text)
af.on_ctcp(nick, uhost, hand, dest, keyword, text)
af.on_join(nick, uhost, hand, chan)
af.on_part(nick, uhost, hand, chan, reason)
af.on_nick(nick, uhost, hand, chan, newnick)

# Send rate-limited outbound messages through the command queue:
af.say("#channel", "hello")
af.notice("nick", "heads up")

# Introspection / management:
af.get_status()
af.reset()
af.stop()  # stop the cleanup thread before process exit
```

## Configuration

Configuration is a `Config` dataclass. Pass one at construction time:

```python
from antiflood import AntiFlood, Config

af = AntiFlood(adapter, config=Config(
    msg_max_count=6,
    msg_time_window=10,
    action="ban",
    ban_time=600,
))
```

All fields (with defaults):

| Field | Default | Meaning |
|---|---|---|
| `msg_max_count` | 4 | max messages per window |
| `msg_time_window` | 8 | sliding window, seconds |
| `ctcp_max_count` | 3 | max CTCP requests per window |
| `ctcp_time_window` | 10 | sliding window, seconds |
| `ctcp_max_payload` | 100 | drop CTCP larger than N bytes |
| `jp_max_count` | 5 | max join+part events per window |
| `jp_time_window` | 15 | sliding window, seconds |
| `nick_max_count` | 3 | max nick changes per window |
| `nick_time_window` | 10 | sliding window, seconds |
| `repeat_max_count` | 3 | max identical messages per window |
| `repeat_time_window` | 30 | sliding window, seconds |
| `action` | `"kickban"` | `ignore` / `kick` / `ban` / `kickban` |
| `ignore_duration` | 300 | seconds to keep auto-ignore active |
| `ban_time` | 300 | seconds until a ban is auto-removed |
| `out_queue_speed_ms` | 2200 | min ms between outbound messages once throttled |
| `out_burst_max` | 5 | messages sent back-to-back before throttling kicks in |
| `cleanup_interval_s` | 5 | cleanup thread interval |
| `chan_flood_max` | 10 | messages from anyone before channel-wide `+m` |
| `chan_flood_window` | 5 | channel-flood window, seconds |
| `chan_moderated_time` | 30 | seconds to keep `+m` set |

## Testing

The module accepts an injectable `clock` and `timer`, so the test suite runs without real sleeps:

```bash
python3 -m unittest test_antiflood -v
```

37 tests, runs in well under a second.

## Docker

```bash
docker build -t irc-antiflood-bot .
docker run -it --rm irc-antiflood-bot \
    python3 antiflood.py irc.server.com 6667 MyBot '#channel'
```

## Development

- Python 3.8+ (uses `typing.Protocol` and `dataclasses`)
- No runtime dependencies — standard library only
- `unittest` for tests

### Design notes

- `IRCAdapter` protocol is the only contact surface with the IRC layer — inject any client that implements `send` / `is_op` / `is_exempt`.
- All flood state is guarded by a single `RLock`. The lock is **never** held while calling back into the adapter, which avoids deadlocks and lets the adapter re-enter safely.
- Time handling uses `time.monotonic` by default so wall-clock jumps do not skew sliding windows. Override via the `clock=` parameter.
- Scheduled actions (unban, unset `+m`, queue drain) go through an injectable `timer=` callable — by default `threading.Timer`, in tests a `FakeTimer` capturing callbacks.

## License

MIT — see [LICENSE](LICENSE).

## Acknowledgements

- irssi 1.4.5 flood protection
- The original `antiflood.tcl` Eggdrop script
