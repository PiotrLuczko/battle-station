#!/usr/bin/env python3
"""
antiflood.py - Python IRC Anti-Flood Bot Module
Based on flood protection mechanisms from irssi 1.4.5 and antiflood.tcl

Implements:
  1. Message flood detection (sliding window, per-nick tracking)
  2. CTCP flood protection
  3. Join/part flood detection
  4. Nick-change flood detection
  5. Repeat flood detection
  6. Auto-ignore with timed expiry
  7. Outbound message rate limiting (command queue)
"""

import time
import threading
from collections import defaultdict, deque
from typing import Dict, List, Tuple, Optional, Callable


class AntiFlood:
    """IRC Anti-Flood Protection Module"""
    
    def __init__(self):
        # Configuration - Message flood (mirrors irssi flood_timecheck / flood_max_msgs)
        self.msg_max_count = 4        # max messages allowed in window
        self.msg_time_window = 8      # sliding window in seconds
        
        # CTCP flood
        self.ctcp_max_count = 3       # max CTCP requests in window
        self.ctcp_time_window = 10     # sliding window in seconds
        self.ctcp_max_payload = 100   # drop CTCP with payload > N bytes (irssi kludge)
        
        # Join/part flood (per-channel)
        self.jp_max_count = 5         # max join/parts in window
        self.jp_time_window = 15      # sliding window in seconds
        
        # Nick-change flood
        self.nick_max_count = 3       # max nick changes in window
        self.nick_time_window = 10    # sliding window in seconds
        
        # Repeat flood (same message repeated)
        self.repeat_max_count = 3     # max identical messages in window
        self.repeat_time_window = 30  # sliding window in seconds
        
        # Auto-ignore / ban
        self.ignore_duration = 300    # seconds to keep ignore active (5 min, like irssi)
        self.action = "kickban"       # action: ignore, kick, ban, kickban
        self.ban_time = 300            # seconds before ban is removed
        
        # Outbound rate limiting (mirrors irssi cmd_queue_speed)
        self.out_queue_speed = 2200    # ms between outbound messages
        self.out_burst_max = 5         # burst size before throttling
        
        # Cleanup
        self.cleanup_interval = 5000   # ms between stale-entry cleanup (irssi: 5000)
        
        # Exempt
        self.exempt_flags = "o|o"      # user flags exempt from flood checks
        
        # Internal state
        self.flood_data = defaultdict(list)  # per-nick tracking
        self.ignore_list = {}               # active auto-ignores
        self.out_queue = deque()             # outbound message queue
        self.out_count = 0                   # messages sent in current burst
        self.out_last_send = 0               # timestamp of last outbound send
        
        # Lock for thread safety
        self.lock = threading.Lock()
        
        # Start cleanup timer
        self.cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True)
        self.cleanup_thread.start()
    
    def _prune_timestamps(self, timestamps: List[float], window: int) -> List[float]:
        """Prune timestamps older than window seconds"""
        cutoff = time.time() - window
        return [ts for ts in timestamps if ts > cutoff]
    
    def _make_mask(self, nick: str, uhost: str) -> str:
        """Build a hostmask from nick!user@host"""
        # *!user@host style mask
        parts = uhost.split('@', 1)
        if len(parts) == 2:
            return f"*!*@{parts[1]}"
        return f"*!{uhost}"
    
    def _check_flood(self, key: str, category: str, max_count: int, time_window: int) -> bool:
        """Check flood for a given category, return True if flood detected"""
        with self.lock:
            idx = f"{category},{key}"
            now = time.time()
            
            # Initialize if not exists
            if idx not in self.flood_data:
                self.flood_data[idx] = []
            
            # Prune old timestamps
            self.flood_data[idx] = self._prune_timestamps(self.flood_data[idx], time_window)
            
            # Append current timestamp
            self.flood_data[idx].append(now)
            
            # Check threshold
            return len(self.flood_data[idx]) > max_count
    
    def _check_repeat(self, nick: str, chan: str, text: str) -> bool:
        """Check repeat flood (tracks message content)"""
        with self.lock:
            idx = f"repeat,{nick},{chan}"
            now = time.time()
            
            # Initialize if not exists
            if idx not in self.flood_data:
                self.flood_data[idx] = []
            
            # Prune old entries
            cutoff = now - self.repeat_time_window
            self.flood_data[idx] = [(ts, txt) for ts, txt in self.flood_data[idx] if ts > cutoff]
            
            # Add current message
            self.flood_data[idx].append((now, text))
            
            # Count identical messages
            count = sum(1 for ts, txt in self.flood_data[idx] if txt == text)
            
            return count > self.repeat_max_count
    
    def _take_action(self, nick: str, uhost: str, hand: str, chan: str, reason: str, 
                    send_command: Callable[[str], None], is_op: Callable[[str], bool]):
        """Handle detected flood"""
        mask = self._make_mask(nick, uhost)
        print(f"antiflood: {reason} from {nick} ({uhost}) on {chan} - action: {self.action}")
        
        if self.action == "ignore":
            # Auto-ignore like irssi autoignore
            self.ignore_list[mask] = time.time() + self.ignore_duration
            # In a real implementation, you'd call the IRC client's ignore function
            print(f"antiflood: ignored {mask} for {self.ignore_duration} seconds")
        
        elif self.action == "kick":
            send_command(f"KICK {chan} {nick} :Flood detected: {reason}")
        
        elif self.action == "ban":
            if is_op(chan):
                send_command(f"MODE {chan} +b {mask}")
                # Schedule unban
                threading.Timer(self.ban_time / 1000, lambda: self._remove_ban(chan, mask, send_command)).start()
        
        elif self.action == "kickban":
            if is_op(chan):
                send_command(f"MODE {chan} +b {mask}")
                send_command(f"KICK {chan} {nick} :Flood detected: {reason}")
                # Schedule unban
                threading.Timer(self.ban_time / 1000, lambda: self._remove_ban(chan, mask, send_command)).start()
    
    def _remove_ban(self, chan: str, mask: str, send_command: Callable[[str], None]):
        """Remove a ban after timeout"""
        if send_command and chan and mask:
            send_command(f"MODE {chan} -b {mask}")
            print(f"antiflood: removed ban {mask} on {chan}")
    
    def _is_exempt(self, hand: str, chan: Optional[str] = None) -> bool:
        """Check if user is exempt from flood checks"""
        # In a real implementation, this would check user flags
        # For now, we'll return False (no exemptions)
        return False
    
    def _is_ignored(self, nick: str, uhost: str) -> bool:
        """Check if user is ignored"""
        mask = self._make_mask(nick, uhost)
        with self.lock:
            if mask in self.ignore_list:
                if time.time() < self.ignore_list[mask]:
                    return True
                else:
                    del self.ignore_list[mask]
        return False
    
    # Public methods for IRC event handlers
    
    def on_pubmsg(self, nick: str, uhost: str, hand: str, chan: str, text: str,
                  send_command: Callable[[str], None], is_op: Callable[[str], bool]) -> bool:
        """Handle public message flood detection"""
        if self._is_exempt(hand, chan):
            return False
        
        if self._is_ignored(nick, uhost):
            return False
        
        # Message flood (per nick per channel)
        key = f"{nick},{chan}"
        if self._check_flood(key, "msg", self.msg_max_count, self.msg_time_window):
            self._take_action(nick, uhost, hand, chan, 
                            f"message flood ({self.msg_max_count} msgs in {self.msg_time_window}s)",
                            send_command, is_op)
            return True
        
        # Repeat flood
        if self._check_repeat(nick, chan, text):
            self._take_action(nick, uhost, hand, chan, "repeat flood",
                            send_command, is_op)
            return True
        
        return False
    
    def on_privmsg(self, nick: str, uhost: str, hand: str, text: str,
                   send_command: Callable[[str], None]) -> bool:
        """Handle private message flood detection"""
        if self._is_exempt(hand):
            return False
        
        if self._is_ignored(nick, uhost):
            return False
        
        key = f"{nick},priv"
        if self._check_flood(key, "msg", self.msg_max_count, self.msg_time_window):
            mask = self._make_mask(nick, uhost)
            self.ignore_list[mask] = time.time() + self.ignore_duration
            print(f"antiflood: private msg flood from {nick} ({uhost}) - ignored")
            return True
        
        return False
    
    def on_ctcp(self, nick: str, uhost: str, hand: str, dest: str, keyword: str, text: str) -> bool:
        """Handle CTCP flood protection"""
        if self._is_exempt(hand):
            return False
        
        # Drop oversized CTCP payload (irssi PING kludge)
        if len(text) > self.ctcp_max_payload:
            print(f"antiflood: dropped oversized CTCP {keyword} from {nick} (payload {len(text)} bytes)")
            return True
        
        key = nick
        if self._check_flood(key, "ctcp", self.ctcp_max_count, self.ctcp_time_window):
            mask = self._make_mask(nick, uhost)
            self.ignore_list[mask] = time.time() + self.ignore_duration
            print(f"antiflood: CTCP flood from {nick} ({uhost}) - ignored")
            return True
        
        return False
    
    def on_join(self, nick: str, uhost: str, hand: str, chan: str,
                send_command: Callable[[str], None], is_op: Callable[[str], bool]) -> bool:
        """Handle join flood detection"""
        if self._is_exempt(hand, chan):
            return False
        
        key = f"{nick},{chan}"
        if self._check_flood(key, "joinpart", self.jp_max_count, self.jp_time_window):
            self._take_action(nick, uhost, hand, chan, "join/part flood",
                            send_command, is_op)
            return True
        
        return False
    
    def on_part(self, nick: str, uhost: str, hand: str, chan: str, text: str,
                send_command: Callable[[str], None], is_op: Callable[[str], bool]) -> bool:
        """Handle part flood detection"""
        if self._is_exempt(hand, chan):
            return False
        
        key = f"{nick},{chan}"
        if self._check_flood(key, "joinpart", self.jp_max_count, self.jp_time_window):
            # Can't kick someone who already parted, but we can ban
            if is_op(chan):
                mask = self._make_mask(nick, uhost)
                send_command(f"MODE {chan} +b {mask}")
                threading.Timer(self.ban_time / 1000, lambda: self._remove_ban(chan, mask, send_command)).start()
                print(f"antiflood: join/part flood from {nick} ({uhost}) on {chan} - banned")
            return True
        
        return False
    
    def on_nick(self, nick: str, uhost: str, hand: str, chan: str, newnick: str,
                send_command: Callable[[str], None], is_op: Callable[[str], bool]) -> bool:
        """Handle nick-change flood detection"""
        if self._is_exempt(hand, chan):
            return False
        
        key = f"{nick},{chan}"
        if self._check_flood(key, "nick", self.nick_max_count, self.nick_time_window):
            self._take_action(newnick, uhost, hand, chan, "nick-change flood",
                            send_command, is_op)
            return True
        
        return False
    
    def on_pubmsg_chanflood(self, nick: str, uhost: str, hand: str, chan: str, text: str,
                            send_command: Callable[[str], None], is_op: Callable[[str], bool]) -> bool:
        """Handle channel-wide flood detection"""
        if self._is_exempt(hand, chan):
            return False
        
        idx = f"chanflood,{chan}"
        now = time.time()
        
        with self.lock:
            # Initialize if not exists
            if idx not in self.flood_data:
                self.flood_data[idx] = []
            
            # Prune old timestamps
            self.flood_data[idx] = self._prune_timestamps(self.flood_data[idx], 5)
            
            # Append current timestamp
            self.flood_data[idx].append(now)
            
            # If >10 messages from anyone in 5 seconds, set +m for 30 seconds
            if len(self.flood_data[idx]) > 10:
                if is_op(chan):
                    print(f"antiflood: channel flood detected on {chan} - setting +m")
                    send_command(f"MODE {chan} +m")
                    threading.Timer(30, lambda: self._unset_moderated(chan, send_command)).start()
                    self.flood_data[idx] = []
            
        return False
    
    def _unset_moderated(self, chan: str, send_command: Callable[[str], None]):
        """Remove moderated mode after timeout"""
        if send_command and chan:
            send_command(f"MODE {chan} -m")
            print(f"antiflood: removed +m on {chan}")
    
    def queue_msg(self, msg_type: str, target: str, text: str,
                  send_command: Callable[[str], None]):
        """Queue outbound message with rate limiting"""
        with self.lock:
            now = time.time() * 1000  # Convert to milliseconds
            elapsed = now - self.out_last_send
            
            # Reset burst counter if enough time has passed
            if elapsed > self.out_queue_speed:
                self.out_count = 0
            
            if self.out_count < self.out_burst_max:
                # Send immediately (burst)
                self._send_out(msg_type, target, text, send_command)
                self.out_count += 1
                self.out_last_send = now
            else:
                # Queue for later delivery
                self.out_queue.append((msg_type, target, text))
                # Schedule drain if not already running
                if len(self.out_queue) == 1:
                    threading.Timer(self.out_queue_speed / 1000, lambda: self._drain_queue(send_command)).start()
    
    def _send_out(self, msg_type: str, target: str, text: str,
                  send_command: Callable[[str], None]):
        """Send a message immediately"""
        if msg_type == "privmsg":
            send_command(f"PRIVMSG {target} :{text}")
        elif msg_type == "notice":
            send_command(f"NOTICE {target} :{text}")
        elif msg_type == "action":
            send_command(f"PRIVMSG {target} :\001ACTION {text}\001")
    
    def _drain_queue(self, send_command: Callable[[str], None]):
        """Process queued messages"""
        with self.lock:
            if len(self.out_queue) == 0:
                return
            
            msg_type, target, text = self.out_queue.popleft()
            self._send_out(msg_type, target, text, send_command)
            self.out_last_send = time.time() * 1000
            
            # Schedule next if more queued
            if len(self.out_queue) > 0:
                threading.Timer(self.out_queue_speed / 1000, lambda: self._drain_queue(send_command)).start()
    
    # Public helper methods for sending rate-limited messages
    
    def say(self, chan: str, text: str, send_command: Callable[[str], None]):
        """Send a message to a channel with rate limiting"""
        self.queue_msg("privmsg", chan, text, send_command)
    
    def notice(self, target: str, text: str, send_command: Callable[[str], None]):
        """Send a notice with rate limiting"""
        self.queue_msg("notice", target, text, send_command)
    
    def _cleanup_loop(self):
        """Periodic cleanup of stale flood data"""
        while True:
            time.sleep(self.cleanup_interval / 1000)
            self._cleanup()
    
    def _cleanup(self):
        """Clean up stale flood data and expired ignores"""
        with self.lock:
            now = time.time()
            
            # Purge old flood entries (anything older than 60 seconds)
            keys_to_remove = []
            for key, timestamps in self.flood_data.items():
                # Handle both simple timestamps and tuples (for repeat detection)
                if timestamps and isinstance(timestamps[0], tuple):
                    # For tuples (timestamp, text), prune based on timestamp
                    self.flood_data[key] = [(ts, txt) for ts, txt in timestamps if ts > now - 60]
                else:
                    # For simple timestamps
                    self.flood_data[key] = self._prune_timestamps(timestamps, 60)
                
                if len(self.flood_data[key]) == 0:
                    keys_to_remove.append(key)
            
            for key in keys_to_remove:
                del self.flood_data[key]
            
            # Purge expired ignores
            masks_to_remove = []
            for mask, expiry in self.ignore_list.items():
                if expiry <= now:
                    masks_to_remove.append(mask)
            
            for mask in masks_to_remove:
                del self.ignore_list[mask]
    
    # Configuration methods
    
    def set_config(self, param: str, value):
        """Set configuration parameter"""
        if hasattr(self, param):
            setattr(self, param, value)
            return True
        return False
    
    def get_config(self, param: str):
        """Get configuration parameter"""
        return getattr(self, param, None)
    
    def get_status(self) -> Dict[str, str]:
        """Get current status as a dictionary"""
        return {
            "message_flood": f"{self.msg_max_count} msgs / {self.msg_time_window}s",
            "ctcp_flood": f"{self.ctcp_max_count} msgs / {self.ctcp_time_window}s",
            "join_part_flood": f"{self.jp_max_count} events / {self.jp_time_window}s",
            "nick_flood": f"{self.nick_max_count} changes / {self.nick_time_window}s",
            "repeat_flood": f"{self.repeat_max_count} msgs / {self.repeat_time_window}s",
            "action": self.action,
            "ignore_duration": f"{self.ignore_duration}s",
            "ban_time": f"{self.ban_time}s"
        }
    
    def reset(self):
        """Reset all flood tracking data"""
        with self.lock:
            self.flood_data.clear()
            self.ignore_list.clear()


# Example usage with a simple IRC client
if __name__ == "__main__":
    import socket
    import sys
    
    class SimpleIRCClient:
        def __init__(self, server, port, nick, channels):
            self.server = server
            self.port = port
            self.nick = nick
            self.channels = channels
            self.socket = None
            self.antiflood = AntiFlood()
            
        def connect(self):
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.connect((self.server, self.port))
            
            # Send initial IRC commands
            self.send(f"NICK {self.nick}")
            self.send(f"USER {self.nick} 0 * :{self.nick}")
            
            # Join channels
            for channel in self.channels:
                self.send(f"JOIN {channel}")
        
        def send(self, command):
            """Send raw IRC command"""
            if self.socket:
                self.socket.send((command + "\r\n").encode())
                print(f"-> {command}")
        
        def is_op(self, channel):
            """Check if bot is op in channel (simplified)"""
            # In a real implementation, you'd track your own mode
            return True
        
        def run(self):
            """Main IRC loop with automatic reconnection"""
            max_reconnect_attempts = 5
            reconnect_delay = 10  # seconds
            
            while max_reconnect_attempts > 0:
                try:
                    self.connect()
                    buffer = ""
                    
                    while True:
                        try:
                            data = self.socket.recv(1024).decode()
                            if not data:
                                print("Connection closed by server")
                                break
                            
                            buffer += data
                            while "\n" in buffer:
                                line, buffer = buffer.split("\n", 1)
                                line = line.strip()
                                if line:
                                    self.handle_line(line)
                        except socket.timeout:
                            # Send PING to keep connection alive
                            self.send("PING :keepalive")
                            continue
                        except ConnectionResetError:
                            print("Connection reset by peer")
                            break
                        except Exception as e:
                            print(f"Error in main loop: {e}")
                            break
                    
                except ConnectionRefusedError:
                    print(f"Connection refused. Retrying in {reconnect_delay} seconds...")
                except Exception as e:
                    print(f"Connection error: {e}")
                
                # Reconnect logic
                max_reconnect_attempts -= 1
                if max_reconnect_attempts > 0:
                    print(f"Reconnecting in {reconnect_delay} seconds... (attempts left: {max_reconnect_attempts})")
                    time.sleep(reconnect_delay)
                    reconnect_delay = min(reconnect_delay * 2, 60)  # Exponential backoff, max 60s
                else:
                    print("Max reconnection attempts reached. Giving up.")
        
        def handle_line(self, line):
            """Handle IRC line"""
            print(f"<- {line}")
            
            parts = line.split()
            if len(parts) < 2:
                return
            
            prefix = parts[0]
            command = parts[1]
            
            # Extract nick and uhost from prefix
            if prefix.startswith(":"):
                prefix = prefix[1:]
                if "!" in prefix:
                    nick, uhost = prefix.split("!", 1)
                else:
                    nick = prefix
                    uhost = ""
            else:
                nick = ""
                uhost = ""
            
            # Handle different IRC commands
            if command == "PRIVMSG":
                if len(parts) >= 3:
                    target = parts[2]
                    text = " ".join(parts[3:])[1:]  # Remove leading :
                    
                    if text.startswith("\001"):
                        # CTCP
                        ctcp_parts = text[1:].split("\001", 1)
                        if len(ctcp_parts) >= 2:
                            keyword = ctcp_parts[0]
                            ctcp_text = ctcp_parts[1]
                            self.antiflood.on_ctcp(nick, uhost, "", target, keyword, ctcp_text)
                    elif target.startswith("#"):
                        # Channel message
                        self.antiflood.on_pubmsg(nick, uhost, "", target, text, self.send, self.is_op)
                        self.antiflood.on_pubmsg_chanflood(nick, uhost, "", target, text, self.send, self.is_op)
                    else:
                        # Private message
                        self.antiflood.on_privmsg(nick, uhost, "", text, self.send)
            
            elif command == "JOIN":
                if len(parts) >= 2:
                    chan = parts[2]
                    self.antiflood.on_join(nick, uhost, "", chan, self.send, self.is_op)
            
            elif command == "PART":
                if len(parts) >= 3:
                    chan = parts[2]
                    text = " ".join(parts[3:])[1:] if parts[3].startswith(":") else ""
                    self.antiflood.on_part(nick, uhost, "", chan, text, self.send, self.is_op)
            
            elif command == "NICK":
                if len(parts) >= 2:
                    newnick = parts[2]
                    # For simplicity, we'll use the first channel we're in
                    if self.channels:
                        self.antiflood.on_nick(nick, uhost, "", self.channels[0], newnick, self.send, self.is_op)
            
            # Handle PING/PONG
            elif command == "PING":
                if len(parts) >= 2:
                    self.send(f"PONG {parts[2]}")
    
    if len(sys.argv) < 5:
        print("Usage: python antiflood.py <server> <port> <nick> <channel1> [<channel2> ...]")
        sys.exit(1)
    
    # Set socket timeout for keepalive
    socket.setdefaulttimeout(300)  # 5 minutes
    
    server = sys.argv[1]
    port = int(sys.argv[2])
    nick = sys.argv[3]
    channels = sys.argv[4:]
    
    client = SimpleIRCClient(server, port, nick, channels)
    client.connect()
    client.run()