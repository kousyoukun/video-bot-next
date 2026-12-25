"""Atomic Redis Lua scripts (design doc section 4/5/6)."""

LEADER_ACQUIRE = """
if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2]) then
  local term = redis.call('INCR', KEYS[2])
  return term
end
return -1
"""

LEADER_RENEW = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return tonumber(redis.call('GET', KEYS[2]) or '0')
end
return -1
"""

LEADER_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

LEADER_CHECK = """
if redis.call('GET', KEYS[1]) == ARGV[1] and tonumber(redis.call('GET', KEYS[2]) or '0') == tonumber(ARGV[2]) then
  return 1
end
return 0
"""

CLAIM_TASK = """
local status = redis.call('HGET', KEYS[1], 'status')
local kind = redis.call('HGET', KEYS[1], 'kind')
local ok = (kind == 'batch' and status == 'expanding') or (kind == 'item' and status == 'queued')
if not ok then
  return 0
end
if redis.call('EXISTS', KEYS[1] .. ':cancel') == 1 then
  return 0
end
if kind == 'item' then
  redis.call('HSET', KEYS[1], 'status', 'running')
end
redis.call('HSET', KEYS[1], 'worker_id', ARGV[1], 'updated_at', ARGV[2])
if redis.call('HEXISTS', KEYS[1], 'started_at') == 0 then
  redis.call('HSET', KEYS[1], 'started_at', ARGV[2])
end
redis.call('HINCRBY', KEYS[1], 'attempts', 1)
redis.call('SET', KEYS[2], ARGV[1], 'PX', ARGV[3])
return 1
"""

RENEW_LEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return 1
end
return 0
"""

RELEASE_LEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

UPDATE_PROGRESS = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then
  return 0
end
redis.call('HSET', KEYS[1], 'progress', ARGV[2], 'updated_at', ARGV[3])
return 1
"""

FINALIZE_TASK = """
if ARGV[7] ~= '' then
  local holder = redis.call('GET', KEYS[2])
  if holder ~= ARGV[7] then
    return 0
  end
end
redis.call('HSET', KEYS[1], 'status', ARGV[1], 'updated_at', ARGV[2], 'finished_at', ARGV[2])
if ARGV[3] ~= '' then redis.call('HSET', KEYS[1], 'result_message_id', ARGV[3]) end
if ARGV[4] ~= '' then redis.call('HSET', KEYS[1], 'result_document_id', ARGV[4]) end
if ARGV[6] ~= '' then redis.call('HSET', KEYS[1], 'error', ARGV[6]) end
redis.call('SREM', KEYS[3], ARGV[9])
redis.call('ZADD', KEYS[4], ARGV[2], ARGV[9])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[5]))
redis.call('DEL', KEYS[2], KEYS[5])
if ARGV[8] == '1' then
  redis.call('XADD', KEYS[6], '*', 'task_id', ARGV[9], 'error', ARGV[6], 'finished_at', ARGV[2])
end
return 1
"""

REQUEUE_BY_WORKER = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then
  return 0
end
redis.call('HSET', KEYS[1], 'status', ARGV[2], 'updated_at', ARGV[3], 'error', ARGV[5])
redis.call('DEL', KEYS[2])
redis.call('XADD', KEYS[3], '*', 'task_id', ARGV[4])
return 1
"""

REAP_REQUEUE = """
if redis.call('EXISTS', KEYS[2]) == 1 then
  return 0
end
redis.call('HSET', KEYS[1], 'status', ARGV[1], 'updated_at', ARGV[2], 'error', ARGV[4])
redis.call('XADD', KEYS[3], '*', 'task_id', ARGV[3])
return 1
"""

SET_SETTING = """
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2], 'updated_by', ARGV[3], 'updated_at', ARGV[4])
local version = redis.call('HINCRBY', KEYS[1], 'version', 1)
return version
"""

SET_COOKIE = """
redis.call('HSET', KEYS[1], 'content', ARGV[1], 'updated_by', ARGV[2], 'updated_at', ARGV[3], 'size', ARGV[4])
local version = redis.call('HINCRBY', KEYS[1], 'version', 1)
return version
"""

COOKIE_DELETE = """
return redis.call('DEL', KEYS[1])
"""
