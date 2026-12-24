from __future__ import annotations

import logging
import time

from services.redis_client import get_redis

logger = logging.getLogger("services.rate_limiter")

_ACQUIRE_SCRIPT = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local data = redis.call("HMGET", key, "tokens", "ts")
local tokens = tonumber(data[1])
local ts = tonumber(data[2])

if tokens == nil then
    tokens = capacity
    ts = now
end

local elapsed = math.max(0, now - ts)
tokens = math.min(capacity, tokens + elapsed * rate)

local allowed = 0
local wait = 0
if tokens >= cost then
    tokens = tokens - cost
    allowed = 1
else
    wait = (cost - tokens) / rate
end

redis.call("HMSET", key, "tokens", tokens, "ts", now)
-- TTL для мусоросборки: capacity/rate * 2, но не меньше 60 сек
local ttl = math.max(60, math.ceil((capacity / rate) * 2))
redis.call("EXPIRE", key, ttl)

return {allowed, tostring(tokens), tostring(wait)}
"""


def acquire(
    name: str,
    rate: float = 30.0,
    capacity: int = 60,
    cost: float = 1.0,
) -> bool:
    r = get_redis()
    if r is None:
        return True
    try:
        result = r.eval(
            _ACQUIRE_SCRIPT,
            1,
            f"rl:{name}",
            rate,
            capacity,
            time.time(),
            cost,
        )
        return bool(int(result[0]))
    except Exception as e:
        logger.debug(f"rate_limiter acquire({name}) failed: {e}")
        return True


def wait_for(
    name: str,
    rate: float = 30.0,
    capacity: int = 60,
    cost: float = 1.0,
    max_wait: float = 10.0,
) -> bool:
    r = get_redis()
    if r is None:
        return True
    deadline = time.monotonic() + max_wait
    while True:
        try:
            result = r.eval(
                _ACQUIRE_SCRIPT,
                1,
                f"rl:{name}",
                rate,
                capacity,
                time.time(),
                cost,
            )
            allowed = bool(int(result[0]))
            if allowed:
                return True
            wait_s = float(result[2])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(wait_s, remaining, 1.0))
        except Exception as e:
            logger.debug(f"rate_limiter wait_for({name}) failed: {e}")
            return True
