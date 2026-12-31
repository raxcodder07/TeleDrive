"""Unit tests for multi-factor Telegram destination validation & tdln JSON parsers."""

from __future__ import annotations

import unittest

from teledrive.backends.destination import assess_destination
from teledrive.backends.telegram_tdln import extract_message_id, parse_json_error, parse_tdln_version


class DestinationAndParserTests(unittest.TestCase):
    def test_private_forum_supergroup_accepted(self) -> None:
        chat = {
            "id": 999,
            "target": "-1009999999999",
            "type": "group",
            "visible_name": "MyCloud",
            "topics": [{"id": 1, "title": "General"}, {"id": 2, "title": "Docs"}],
        }
        a = assess_destination(chat, export_probe=lambda _: True)
        self.assertTrue(a.supported)
        self.assertFalse(a.is_public)
        self.assertFalse(a.requires_public_confirm)
        self.assertTrue(a.export_probe_ok)

    def test_legacy_basic_group_with_dash_username_rejected(self) -> None:
        # Real tdln v0.2.6 quirk: legacy groups emit username: '-'
        chat = {"id": 123, "target": "-123456", "type": "group", "visible_name": "OldGroup", "username": "-"}
        a = assess_destination(chat)
        self.assertFalse(a.supported)
        self.assertFalse(a.is_public)
        self.assertIn("Topics", a.reason)

    def test_public_supergroup_warns_and_requires_confirm(self) -> None:
        chat = {
            "id": 999,
            "target": "-1009999999999",
            "type": "group",
            "visible_name": "PubCloud",
            "username": "pubcloud_example",
            "topics": [{"id": 1, "title": "General"}],
        }
        a = assess_destination(chat, export_probe=lambda _: True)
        self.assertTrue(a.supported)
        self.assertTrue(a.is_public)
        self.assertTrue(a.requires_public_confirm)

    def test_broadcast_channel_private_chat_and_failed_probe_rejected(self) -> None:
        self.assertFalse(assess_destination({"target": "-1001234567890", "type": "channel"}).supported)
        self.assertFalse(assess_destination({"target": "user:777000", "type": "private"}).supported)
        forum = {
            "target": "-1009999999999", "type": "group", "visible_name": "Denied",
            "topics": [{"id": 1, "title": "General"}],
        }
        self.assertFalse(assess_destination(forum, export_probe=lambda _: False).supported)

    def test_tdln_receipt_and_error_parsers(self) -> None:
        self.assertEqual(extract_message_id({"sent_message_ids": [42]}), 42)
        self.assertEqual(extract_message_id({"url": "https://t.me/c/999/88"}), 88)
        self.assertEqual(parse_tdln_version("Version: 0.2.6\nOS/Arch: linux/x86_64"), (0, 2, 6))
        msg, code, retryable = parse_json_error(
            '{"category":"usage","code":"usage","exit_code":2,"message":"Invalid arguments","retryable":false,"schema_version":1,"type":"error"}',
            exit_code=2,
        )
        self.assertEqual(code, "usage")
        self.assertFalse(retryable)
        self.assertIn("Invalid arguments", msg)
        _, _, net_retry = parse_json_error("network timeout", exit_code=4)
        self.assertTrue(net_retry)
