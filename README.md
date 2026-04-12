# IRC Anti-Flood Bot

A Python IRC bot with comprehensive flood protection, inspired by irssi's flood protection mechanisms and the original antiflood.tcl script.

## Features

- **Message Flood Detection**: Sliding window tracking per nick/channel
- **CTCP Flood Protection**: Rate limiting and payload size checking
- **Join/Part Flood Detection**: Per-channel tracking
- **Nick-Change Flood Detection**: Prevent rapid nick changes
- **Repeat Flood Detection**: Detect identical messages
- **Auto-Ignore with Timed Expiry**: Temporary ignore for flooders
- **Outbound Message Rate Limiting**: Command queue with burst support
- **Channel-Wide Flood Protection**: Set +m mode when many users flood
- **Configurable Actions**: ignore, kick, ban, or kickban
- **Automatic Reconnection**: Robust handling of connection issues
- **Thread-Safe**: Safe for multi-threaded applications

## Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/irc-antiflood-bot.git
cd irc-antiflood-bot

# Install dependencies (none required for basic usage)
python3 -m pip install -r requirements.txt  # If you create a requirements.txt
```

## Usage

### As a Standalone IRC Bot

```bash
python3 antiflood.py <server> <port> <nickname> <channel1> [<channel2> ...]

# Example:
python3 antiflood.py irc.libera.chat 6697 MyBot #mychannel #anotherchannel
```

### As a Module in Your IRC Client

```python
from antiflood import AntiFlood

# Create antiflood instance
antiflood = AntiFlood()

# Configure (optional)
antiflood.msg_max_count = 5  # Allow 5 messages instead of 4
antiflood.action = "kickban"  # Default action

# Handle IRC events
def on_privmsg(nick, uhost, hand, target, text):
    if target.startswith('#'):
        # Channel message
        antiflood.on_pubmsg(nick, uhost, hand, target, text, send_command, is_op)
        antiflood.on_pubmsg_chanflood(nick, uhost, hand, target, text, send_command, is_op)
    else:
        # Private message
        antiflood.on_privmsg(nick, uhost, hand, text, send_command)

def on_join(nick, uhost, hand, channel):
    antiflood.on_join(nick, uhost, hand, channel, send_command, is_op)

def on_part(nick, uhost, hand, channel, text):
    antiflood.on_part(nick, uhost, hand, channel, text, send_command, is_op)

def on_nick(nick, uhost, hand, channel, newnick):
    antiflood.on_nick(nick, uhost, hand, channel, newnick, send_command, is_op)

def on_ctcp(nick, uhost, hand, dest, keyword, text):
    antiflood.on_ctcp(nick, uhost, hand, dest, keyword, text)

# Send rate-limited messages
antiflood.say("#channel", "Hello world!", send_command)
antiflood.notice("username", "Important notice", send_command)

# Get current status
status = antiflood.get_status()
print("Current flood protection status:", status)

# Reset all flood tracking data
antiflood.reset()
```

## Configuration

The bot can be configured by setting attributes on the `AntiFlood` instance:

### Message Flood Settings
- `msg_max_count`: Max messages allowed in window (default: 4)
- `msg_time_window`: Sliding window in seconds (default: 8)

### CTCP Flood Settings
- `ctcp_max_count`: Max CTCP requests in window (default: 3)
- `ctcp_time_window`: Sliding window in seconds (default: 10)
- `ctcp_max_payload`: Drop CTCP with payload > N bytes (default: 100)

### Join/Part Flood Settings
- `jp_max_count`: Max join/parts in window (default: 5)
- `jp_time_window`: Sliding window in seconds (default: 15)

### Nick-Change Flood Settings
- `nick_max_count`: Max nick changes in window (default: 3)
- `nick_time_window`: Sliding window in seconds (default: 10)

### Repeat Flood Settings
- `repeat_max_count`: Max identical messages in window (default: 3)
- `repeat_time_window`: Sliding window in seconds (default: 30)

### Action Settings
- `action`: Action to take ("ignore", "kick", "ban", "kickban") (default: "kickban")
- `ignore_duration`: Seconds to keep ignore active (default: 300)
- `ban_time`: Seconds before ban is removed (default: 300)

### Rate Limiting Settings
- `out_queue_speed`: MS between outbound messages (default: 2200)
- `out_burst_max`: Burst size before throttling (default: 5)

### Runtime Configuration Methods
```python
# Set configuration parameter
antiflood.set_config("msg_max_count", 6)

# Get configuration parameter
value = antiflood.get_config("msg_max_count")

# Get full status
status = antiflood.get_status()

# Reset all tracking data
antiflood.reset()
```

## Running Tests

```bash
# Run unit tests
python3 test_antiflood.py

# Or with verbose output
python3 -m unittest test_antiflood.py -v
```

## Docker Usage

```bash
# Build Docker image
docker build -t irc-antiflood-bot .

# Run the bot
docker run -it --rm irc-antiflood-bot python3 antiflood.py irc.server.com 6667 MyBot #channel
```

## Development

### Requirements
- Python 3.6+
- No external dependencies for core functionality
- `unittest` (included in standard library) for testing

### Test Coverage
The test suite covers:
- All flood detection mechanisms
- Rate limiting functionality
- Action handling (kick, ban, ignore, kickban)
- Configuration management
- Thread safety
- Sliding window algorithms

### Adding New Features
1. Add new flood detection methods to the `AntiFlood` class
2. Add corresponding unit tests
3. Update documentation

## License

MIT License - See [LICENSE](LICENSE) file for details.

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.

### Contribution Guidelines
1. Write tests for new features
2. Follow existing code style
3. Update documentation
4. Keep changes focused and minimal

## Support

For issues, questions, or suggestions, please open a GitHub issue.

## Acknowledgements

- Inspired by irssi 1.4.5 flood protection
- Based on the original antiflood.tcl Eggdrop script
- Thanks to all contributors and testers