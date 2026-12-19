# Redis key management

Redis keys are named in two places only: keys several services share are in this directory (login sessions in `session.py`; cache, rate limiting and queues in `cache.py`; the common prefix and TTLs in `base.py`); keys only one service uses are in that service's `redis_keys.py` (such as the one-time challenges, the OAuth client documents and the users' session indexes in `services/auth/redis_keys.py`). Both build keys with `PREFIX`, `Namespace` and `build_key()` from `base.py`. Business code only reads and writes data; keys, prefixes and scan patterns all come from these two places.

## Conventions

- Fixed keys are module-level constants; dynamic keys are named functions or static methods with type annotations.
- The string of a key that is live is part of the persistence contract: a refactor may move the definition, never rename it silently.
- `SCAN` patterns, Streams, consumer groups, distributed locks, idempotency, cache generations and resource keys must all be managed centrally as well.
- Constructors only do deterministic normalization and the validation they need; they do not touch Redis and contain no business flow.
- A new key goes where it belongs: in that service's `redis_keys.py` when only one service uses it, in this directory only when two or more services need it; either way, add a string compatibility test.

The expiry policy, failure semantics and data sensitivity of Redis keys remain the callers' responsibility; central naming does not mean every kind of data belongs in Redis as its primary store.
