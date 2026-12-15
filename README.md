# battle-station

An IRC anti-flood bot in Python, modelled on the flood protection in irssi 1.4.5. It runs on its own or as a module
inside another IRC client.

It watches each nick on each channel for message floods, repeated lines, CTCP floods (with a cap on the payload size),
join/part floods and nick-change floods. When many people flood at once it sets the channel `+m` for a while. The
response is configurable: a timed ignore, kick, ban or kickban. Outgoing messages go through a queue with a burst
allowance, like irssi's command queue.

## Installation

Python 3.10+ and the standard library only, so there is nothing to install. `requirements.txt` lists only optional
development tools.

## Usage

### As a standalone IRC bot

```bash
python3 battle_station.py --server <host> --port <port> --nick <nickname> \
    --channel <channel> [--channel <channel> ...] [--password <nickserv-password>]

# Example:
python3 battle_station.py --server irc.libera.chat --port 6667 --nick MyBot \
    --channel '#mychannel'

# With NickServ IDENTIFY (password can also come from IRC_PASSWORD env var):
IRC_PASSWORD=secret python3 battle_station.py --server irc.libera.chat --nick MyBot \
    --channel '#mychannel'
```

If `--password` (or the `IRC_PASSWORD` environment variable) is supplied, the bot
sends `PRIVMSG NickServ :IDENTIFY <password>` after receiving the server welcome
(`001`), then joins the configured channels.

### As a module in your IRC client

The module talks to your IRC layer through an `IRCAdapter` protocol. Provide an object with three methods:

```python
from typing import Optional
from battle_station import AntiFlood, Config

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
from battle_station import AntiFlood, Config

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
python3 -m unittest test_battle_station -v
```

37 tests, runs in well under a second.

## Docker

```bash
docker build -t battle-station .
docker run -it --rm battle-station \
    python3 battle_station.py --server irc.server.com --port 6667 --nick MyBot --channel '#channel'
```

## Design notes

- The `IRCAdapter` protocol is the only contact with the IRC layer: any client that implements `send`, `is_op` and
  `is_exempt` can be plugged in.
- All flood state is guarded by a single `RLock`. The lock is never held while calling back into the adapter, which
  avoids deadlocks and lets the adapter re-enter safely.
- Time comes from `time.monotonic` by default, so wall-clock jumps do not skew the sliding windows. Override it with
  the `clock=` parameter.
- Scheduled actions (unban, unsetting `+m`, draining the queue) go through an injectable `timer=` callable:
  `threading.Timer` by default, a `FakeTimer` that captures callbacks in the tests.

## License

MIT — see [LICENSE](LICENSE).
