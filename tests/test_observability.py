# pyright: reportAttributeAccessIssue=false, reportArgumentType=false

import logging

import pytest

from services import observability as obs


def test_scrub_removes_tokens_keys_and_cards():
    text = ("bot 1234567890:" + "A" * 35 + " golden_key=" + "a" * 32 + " password: password1 "
            "card 4111 1111 1111 1111 fernet " + "B" * 43 + "=")
    out = obs.scrub(text)
    assert "A" * 35 not in out
    assert "a" * 32 not in out
    assert "password1" not in out
    assert "4111 1111 1111 1111" not in out
    assert "B" * 43 not in out
    assert "[REDACTED]" in out


def test_scrub_redacts_secret_keys_in_nested_payloads():
    event = {"extra": {"golden_key": "abc", "proxy": "1.2.3.4:80:u:p", "order_id": "ABCD1234"},
             "breadcrumbs": [{"message": "token=supersecretvalue"}]}
    out = obs.scrub(event)
    assert out["extra"]["golden_key"] == "[REDACTED]"
    assert out["extra"]["proxy"] == "[REDACTED]"
    assert out["extra"]["order_id"] == "ABCD1234"
    assert "supersecretvalue" not in out["breadcrumbs"][0]["message"]


def test_order_log_writes_one_scrubbed_line(caplog):
    with caplog.at_level(logging.INFO, logger="orders"):
        obs.order_log("received", "ABCD1234", 12, 55, lot=777, price=199.0, note="golden_key=" + "f" * 32)
    line = caplog.records[-1].getMessage()
    assert line.startswith("order=ABCD1234 account=12 user=55 step=received")
    assert "lot=777" in line and "price=199.0" in line
    assert "f" * 32 not in line


def test_order_events_are_traced_and_errors_still_raise(monkeypatch, caplog):
    import workers.event_handlers as eh
    from funpay_api.runner import NewOrderEvent

    event = NewOrderEvent(order_id="ORD00001", buyer="b", lot_name="L", price=10.0, status="paid", lot_id=5)
    monkeypatch.setattr(eh, "handle_new_order", lambda *a, **k: None)
    with caplog.at_level(logging.INFO, logger="orders"):
        eh.handle_event(None, 1, 2, None, event)
    steps = [r.getMessage().split("step=")[1].split()[0] for r in caplog.records if r.name == "orders"]
    assert steps[-2:] == ["received", "handled"]

    def boom(*a, **k):
        raise ValueError("x")

    monkeypatch.setattr(eh, "handle_new_order", boom)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="orders"), pytest.raises(ValueError):
        eh.handle_event(None, 1, 2, None, event)
    assert any("step=failed" in r.getMessage() and "error=ValueError" in r.getMessage() for r in caplog.records)


def test_sentry_disabled_without_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert obs.init_sentry() is False


def test_sentry_init_scrubs_events(monkeypatch):
    import sentry_sdk

    captured = {}
    monkeypatch.setenv("SENTRY_DSN", "https://key@o0.ingest.sentry.io/0")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: captured.update(kw))
    assert obs.init_sentry() is True
    assert captured["send_default_pii"] is False
    sent = captured["before_send"]({"message": "token=abcdefghijk", "extra": {"golden_key": "x"}}, {})
    assert "abcdefghijk" not in sent["message"]
    assert sent["extra"]["golden_key"] == "[REDACTED]"
