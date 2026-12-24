from funpay_api.runner import NewMessageEvent

from workers.priority_event_worker import _event_stream_lock_key


def test_buyer_messages_do_not_share_the_slow_order_lock():
    message = object.__new__(NewMessageEvent)

    assert _event_stream_lock_key(message, "buyer:alice") == "message:buyer:alice"
    assert _event_stream_lock_key(object(), "buyer:alice") == "order:buyer:alice"


def test_messages_from_one_buyer_still_share_one_ordered_lock():
    first = object.__new__(NewMessageEvent)
    second = object.__new__(NewMessageEvent)

    assert _event_stream_lock_key(first, "buyer:alice") == _event_stream_lock_key(
        second,
        "buyer:alice",
    )
