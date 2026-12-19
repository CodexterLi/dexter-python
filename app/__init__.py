"""
The shared kernel every service is built on

Configuration, PostgreSQL and Redis, errors, rate limiting, CSRF, logging and
telemetry, token verification, and the two factories: app.http.factory.create_api
and app.worker.factory.create_worker. No business code: that lives in services/,
and nothing here imports it (tests/test_architecture.py).
"""

__version__ = "0.1.0"
