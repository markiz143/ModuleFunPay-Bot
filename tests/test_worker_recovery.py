import concurrent.futures
import threading


async def test_watchdog_restarts_process_when_funpay_poller_dies(monkeypatch):
    from workers import reliability_watchdog

    stop_event = threading.Event()
    priority_future = concurrent.futures.Future()
    poller_future = concurrent.futures.Future()
    poller_future.set_result(None)
    monotonic_values = iter((0.0, 21.0))
    exit_codes = []

    async def run_in_lane(_lane, func, *args, **kwargs):
        return func(*args, **kwargs)

    async def stop_after_check(_stop_event, _timeout):
        return _stop_event.is_set()

    def process_exit(code):
        exit_codes.append(code)
        stop_event.set()

    monkeypatch.setattr(reliability_watchdog.time, "monotonic", lambda: next(monotonic_values))
    monkeypatch.setattr(reliability_watchdog.runtime, "run_in_lane", run_in_lane)
    monkeypatch.setattr(
        reliability_watchdog,
        "queue_metrics",
        lambda _account_id: {"oldest_age": 0, "depth": 0, "dead": 0},
    )
    monkeypatch.setattr(reliability_watchdog, "sleep_or_stop", stop_after_check)
    monkeypatch.setattr(reliability_watchdog.os, "_exit", process_exit)

    await reliability_watchdog.reliability_watchdog_loop(
        manager=type("Manager", (), {"bot": object()})(),
        account_id=2,
        user_id=100,
        stop_event=stop_event,
        priority_future=priority_future,
        poller_future=poller_future,
    )

    assert exit_codes == [76]
