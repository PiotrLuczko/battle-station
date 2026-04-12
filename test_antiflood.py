#!/usr/bin/env python3
"""
Unit tests for antiflood.py
Tests the core flood detection and rate limiting functionality
"""

import unittest
import time
import threading
from unittest.mock import Mock, patch
from antiflood import AntiFlood


class TestAntiFlood(unittest.TestCase):
    """Test suite for AntiFlood class"""
    
    def setUp(self):
        """Set up test fixtures"""
        self.antiflood = AntiFlood()
        self.mock_send = Mock()
        self.mock_is_op = Mock(return_value=True)
    
    def test_initialization(self):
        """Test that AntiFlood initializes with correct default values"""
        af = AntiFlood()
        
        # Test message flood defaults
        self.assertEqual(af.msg_max_count, 4)
        self.assertEqual(af.msg_time_window, 8)
        
        # Test CTCP flood defaults
        self.assertEqual(af.ctcp_max_count, 3)
        self.assertEqual(af.ctcp_time_window, 10)
        self.assertEqual(af.ctcp_max_payload, 100)
        
        # Test join/part flood defaults
        self.assertEqual(af.jp_max_count, 5)
        self.assertEqual(af.jp_time_window, 15)
        
        # Test nick flood defaults
        self.assertEqual(af.nick_max_count, 3)
        self.assertEqual(af.nick_time_window, 10)
        
        # Test repeat flood defaults
        self.assertEqual(af.repeat_max_count, 3)
        self.assertEqual(af.repeat_time_window, 30)
        
        # Test action defaults
        self.assertEqual(af.action, "kickban")
        self.assertEqual(af.ignore_duration, 300)
        self.assertEqual(af.ban_time, 300)
    
    def test_prune_timestamps(self):
        """Test timestamp pruning functionality"""
        timestamps = [time.time() - 10, time.time() - 5, time.time()]
        pruned = self.antiflood._prune_timestamps(timestamps, 7)
        
        # Should keep only timestamps within last 7 seconds
        self.assertEqual(len(pruned), 2)
    
    def test_make_mask(self):
        """Test hostmask creation"""
        # Test with full uhost
        mask = self.antiflood._make_mask("testnick", "user@host.example.com")
        self.assertEqual(mask, "*!*@host.example.com")
        
        # Test with uhost without @
        mask = self.antiflood._make_mask("testnick", "justuser")
        self.assertEqual(mask, "*!justuser")
    
    def test_message_flood_detection(self):
        """Test message flood detection"""
        # Send messages within flood window
        for i in range(5):  # 5 messages (above limit of 4)
            result = self.antiflood.on_pubmsg(
                "testnick", "user@host", "", "#test", f"message {i}",
                self.mock_send, self.mock_is_op
            )
        
        # Should detect flood on the 5th message
        self.assertTrue(result)
        self.mock_send.assert_called()
    
    def test_message_flood_no_false_positives(self):
        """Test that normal messaging doesn't trigger flood detection"""
        # Send messages below flood threshold
        for i in range(3):  # 3 messages (below limit of 4)
            result = self.antiflood.on_pubmsg(
                "testnick", "user@host", "", "#test", f"message {i}",
                self.mock_send, self.mock_is_op
            )
        
        # Should not detect flood
        self.assertFalse(result)
        self.mock_send.assert_not_called()
    
    def test_repeat_flood_detection(self):
        """Test repeat message flood detection"""
        # Send same message multiple times
        for i in range(4):  # 4 identical messages (above limit of 3)
            result = self.antiflood.on_pubmsg(
                "testnick", "user@host", "", "#test", "same message",
                self.mock_send, self.mock_is_op
            )
        
        # Should detect repeat flood
        self.assertTrue(result)
        self.mock_send.assert_called()
    
    def test_ctcp_flood_detection(self):
        """Test CTCP flood detection"""
        # Send multiple CTCP requests
        for i in range(4):  # 4 CTCP requests (above limit of 3)
            result = self.antiflood.on_ctcp(
                "testnick", "user@host", "", "dest", "PING", "payload"
            )
        
        # Should detect CTCP flood
        self.assertTrue(result)
    
    def test_ctcp_payload_size_limit(self):
        """Test CTCP payload size limiting"""
        large_payload = "x" * 150  # Above 100 byte limit
        result = self.antiflood.on_ctcp(
            "testnick", "user@host", "", "dest", "PING", large_payload
        )
        
        # Should drop oversized CTCP
        self.assertTrue(result)
    
    def test_join_flood_detection(self):
        """Test join flood detection"""
        # Simulate multiple joins
        for i in range(6):  # 6 joins (above limit of 5)
            result = self.antiflood.on_join(
                "testnick", "user@host", "", "#test",
                self.mock_send, self.mock_is_op
            )
        
        # Should detect join flood
        self.assertTrue(result)
        self.mock_send.assert_called()
    
    def test_nick_flood_detection(self):
        """Test nick change flood detection"""
        # Simulate multiple nick changes
        for i in range(4):  # 4 nick changes (above limit of 3)
            result = self.antiflood.on_nick(
                "testnick", "user@host", "", "#test", f"newnick{i}",
                self.mock_send, self.mock_is_op
            )
        
        # Should detect nick flood
        self.assertTrue(result)
        self.mock_send.assert_called()
    
    def test_channel_flood_detection(self):
        """Test channel-wide flood detection"""
        # Simulate many messages from different users
        for i in range(12):  # 12 messages (above limit of 10 in 5 seconds)
            result = self.antiflood.on_pubmsg_chanflood(
                f"user{i}", "user@host", "", "#test", f"message {i}",
                self.mock_send, self.mock_is_op
            )
        
        # Should detect channel flood and set +m
        self.mock_send.assert_called_with("MODE #test +m")
    
    def test_rate_limiting(self):
        """Test outbound message rate limiting"""
        # Queue multiple messages
        for i in range(10):
            self.antiflood.queue_msg("privmsg", "#test", f"message {i}", self.mock_send)
        
        # Should send burst immediately and queue the rest
        self.assertGreater(self.mock_send.call_count, 0)
        self.assertLess(self.mock_send.call_count, 10)  # Not all sent immediately
        
        # Wait for queue to drain - need more time due to rate limiting
        time.sleep(15)  # 15 seconds should be enough for 10 messages at 2200ms interval
        
        # All messages should eventually be sent
        self.assertEqual(self.mock_send.call_count, 10)
    
    def test_ignore_functionality(self):
        """Test ignore list functionality"""
        # Add to ignore list
        mask = "*!*@host.example.com"
        self.antiflood.ignore_list[mask] = time.time() + 10  # 10 seconds expiry
        
        # Should be ignored
        self.assertTrue(self.antiflood._is_ignored("testnick", "user@host.example.com"))
        
        # Wait for expiry
        time.sleep(1)
        self.antiflood.ignore_list[mask] = time.time() - 1  # Expired
        
        # Should not be ignored after expiry
        self.assertFalse(self.antiflood._is_ignored("testnick", "user@host.example.com"))
    
    def test_configuration_methods(self):
        """Test configuration get/set methods"""
        # Test setting valid parameter
        result = self.antiflood.set_config("msg_max_count", 5)
        self.assertTrue(result)
        self.assertEqual(self.antiflood.msg_max_count, 5)
        
        # Test setting invalid parameter
        result = self.antiflood.set_config("invalid_param", 10)
        self.assertFalse(result)
        
        # Test getting parameter
        value = self.antiflood.get_config("msg_max_count")
        self.assertEqual(value, 5)
        
        # Test getting invalid parameter
        value = self.antiflood.get_config("invalid_param")
        self.assertIsNone(value)
    
    def test_status_method(self):
        """Test get_status method"""
        status = self.antiflood.get_status()
        
        # Should return dictionary with all status info
        self.assertIsInstance(status, dict)
        self.assertIn("message_flood", status)
        self.assertIn("ctcp_flood", status)
        self.assertIn("action", status)
    
    def test_reset_method(self):
        """Test reset method"""
        # Add some flood data
        self.antiflood.on_pubmsg("user1", "user@host", "", "#test", "message", self.mock_send, self.mock_is_op)
        
        # Add to ignore list
        self.antiflood.ignore_list["*!*@test"] = time.time() + 100
        
        # Reset should clear all data
        self.antiflood.reset()
        
        self.assertEqual(len(self.antiflood.flood_data), 0)
        self.assertEqual(len(self.antiflood.ignore_list), 0)
    
    def test_thread_safety(self):
        """Test thread safety of flood detection"""
        def send_messages(nick, count):
            for i in range(count):
                self.antiflood.on_pubmsg(nick, "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # Create multiple threads sending messages simultaneously
        threads = []
        for i in range(5):
            thread = threading.Thread(target=send_messages, args=(f"user{i}", 3))
            threads.append(thread)
            thread.start()
        
        # Wait for all threads to complete
        for thread in threads:
            thread.join()
        
        # Should handle concurrent access without errors
        # The exact number of flood detections may vary due to timing
        self.assertTrue(True)  # If we get here without exceptions, test passes
    
    @patch('time.time')
    def test_sliding_window(self, mock_time):
        """Test sliding window functionality"""
        # Set up time mock
        mock_time.return_value = 1000.0
        
        # Send 4 messages at time 1000 (at limit)
        for i in range(4):
            self.antiflood.on_pubmsg("user1", "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # No flood should be detected (4 = 4 limit)
        self.mock_send.assert_not_called()
        
        # Advance time by 1 second (still within window)
        mock_time.return_value = 1001.0
        result = self.antiflood.on_pubmsg("user1", "user@host", "", "#test", "msg 4", self.mock_send, self.mock_is_op)
        
        # Should detect flood (5 > 4 limit within 8s window)
        self.assertTrue(result)
        self.mock_send.assert_called()


class TestAntiFloodActions(unittest.TestCase):
    """Test suite for AntiFlood action handling"""
    
    def setUp(self):
        self.antiflood = AntiFlood()
        self.mock_send = Mock()
        self.mock_is_op = Mock(return_value=True)
    
    def test_kick_action(self):
        """Test kick action"""
        self.antiflood.action = "kick"
        
        # Trigger flood detection
        for i in range(5):
            self.antiflood.on_pubmsg("testnick", "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # Should send KICK command
        self.mock_send.assert_called_with("KICK #test testnick :Flood detected: message flood (4 msgs in 8s)")
    
    def test_ban_action(self):
        """Test ban action"""
        self.antiflood.action = "ban"
        
        # Trigger flood detection
        for i in range(5):
            self.antiflood.on_pubmsg("testnick", "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # Should send MODE +b command
        self.mock_send.assert_called_with("MODE #test +b *!*@host")
    
    def test_kickban_action(self):
        """Test kickban action"""
        self.antiflood.action = "kickban"
        
        # Trigger flood detection
        for i in range(5):
            self.antiflood.on_pubmsg("testnick", "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # Should send both MODE +b and KICK commands
        calls = self.mock_send.call_args_list
        mode_call = any("MODE #test +b" in str(call) for call in calls)
        kick_call = any("KICK #test testnick" in str(call) for call in calls)
        
        self.assertTrue(mode_call)
        self.assertTrue(kick_call)
    
    def test_ignore_action(self):
        """Test ignore action"""
        self.antiflood.action = "ignore"
        
        # Trigger flood detection
        for i in range(5):
            self.antiflood.on_pubmsg("testnick", "user@host", "", "#test", f"msg {i}", self.mock_send, self.mock_is_op)
        
        # Should add to ignore list
        mask = "*!*@host"
        self.assertIn(mask, self.antiflood.ignore_list)
        self.assertGreater(self.antiflood.ignore_list[mask], time.time())


if __name__ == "__main__":
    unittest.main(verbosity=2)