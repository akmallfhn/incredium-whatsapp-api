import unittest

from app.modules.instagram.schema import IgWebhookBody
from app.modules.instagram.service import (
    customer_igsid,
    messaging_events,
    meta_timestamp_to_datetime,
)


class InstagramWebhookParseTest(unittest.TestCase):
    def test_millisecond_timestamp_is_accepted(self) -> None:
        value = meta_timestamp_to_datetime(1569262485349)
        self.assertEqual(value.year, 2019)

    def test_inbound_customer_is_sender(self) -> None:
        event = {
            "sender": {"id": "customer-1"},
            "recipient": {"id": "ig-business"},
            "message": {"mid": "m1", "text": "halo"},
        }
        self.assertEqual(customer_igsid(event, "ig-business"), "customer-1")

    def test_echo_customer_is_recipient(self) -> None:
        event = {
            "sender": {"id": "ig-business"},
            "recipient": {"id": "customer-1"},
            "message": {"mid": "m1", "text": "siap", "is_echo": True},
        }
        self.assertEqual(customer_igsid(event, "ig-business"), "customer-1")

    def test_messaging_array_and_changes_are_merged(self) -> None:
        body = IgWebhookBody.model_validate(
            {
                "object": "instagram",
                "entry": [
                    {
                        "id": "ig-business",
                        "messaging": [{"sender": {"id": "a"}, "message": {"mid": "1"}}],
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "sender": {"id": "b"},
                                    "recipient": {"id": "ig-business"},
                                    "message": {"mid": "2", "text": "hai"},
                                },
                            },
                            {"field": "comments", "value": {"id": "c1"}},
                        ],
                    }
                ],
            }
        )
        events, skipped = messaging_events(body.entry[0])
        self.assertEqual(len(events), 2)
        self.assertEqual(skipped, ["comments"])
