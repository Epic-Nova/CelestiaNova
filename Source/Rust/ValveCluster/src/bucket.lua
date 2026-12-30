-- All keys for a request share a slot. Use the writer's clock and integer
-- refill credit, just like ValveCore. Never double-charge a partially denied
-- pair (the endpoint and, under pressure, a second, more restrictive bucket).
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local changes = {}
local wait = 0
for i,key in ipairs(KEYS) do
    local offset = (i-1)*3
    local burst,rate,cost = tonumber(ARGV[offset+1]),tonumber(ARGV[offset+2]),tonumber(ARGV[offset+3])
    local cap = burst * cost
    local policy = ARGV[offset+1]..'/'..ARGV[offset+2]..'/'..ARGV[offset+3]
    local row = redis.call('GET', key)
    local credit, stamp = cap, now
    if row then
        local spec, ts, balance = string.match(row, '^([%d/]+):(%d+):(%d+)$')
        if spec ~= policy or tonumber(balance) > cap then
            return redis.error_reply('Inconsistent ValveCore policy or bucket')
        end
        stamp = math.max(now, tonumber(ts))
        local elapsed = math.min(math.ceil(cap / rate), stamp - tonumber(ts))
        credit = math.min(cap, tonumber(balance) + elapsed * rate)
    end
    if credit < cost then
        wait = math.max(wait, stamp - now + math.ceil((cost - credit) / rate))
    end
    changes[i] = { policy .. string.format(':%.0f:%.0f', stamp, credit - cost),
                   math.ceil((cap - credit + cost) / rate) + stamp - now }
end
if wait > 0 then return math.ceil(wait / 1000) end
for i,key in ipairs(KEYS) do
    redis.call('SET', key, changes[i][1], 'PX', changes[i][2])
end
return 0
