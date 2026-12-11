-- Sliding-window log on a ZSET. Atomic: trim expired, count, add only if under the limit.
-- KEYS[1] zset key
-- ARGV[1] limit, ARGV[2] window_ms, ARGV[3] unique member, ARGV[4] optional now_ms (tests only)
-- Returns {allowed (0|1), retry_after_ms}
local now_ms
if ARGV[4] and ARGV[4] ~= '' then
  now_ms = tonumber(ARGV[4])
else
  local t = redis.call('TIME')
  now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
end
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms - window)
local count = redis.call('ZCARD', KEYS[1])
if count < limit then
  redis.call('ZADD', KEYS[1], now_ms, ARGV[3])
  redis.call('PEXPIRE', KEYS[1], window)
  return {1, 0}
end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
local retry = tonumber(oldest[2]) + window - now_ms
if retry < 1 then retry = 1 end
return {0, retry}
