"""Centralized scraper configuration.

Reads from Django settings (which in turn reads from env vars).
"""
from __future__ import annotations


class ScraperConfig:
    """Lazy config that reads from Django settings at access time."""

    @property
    def user_agent(self) -> str:
        from django.conf import settings as dj
        return dj.SCRAPER_USER_AGENT

    @property
    def request_timeout_seconds(self) -> int:
        from django.conf import settings as dj
        return dj.SCRAPER_REQUEST_TIMEOUT

    @property
    def max_concurrent_requests(self) -> int:
        from django.conf import settings as dj
        return dj.SCRAPER_MAX_CONCURRENT

    @property
    def requests_per_second_per_host(self) -> float:
        from django.conf import settings as dj
        return dj.SCRAPER_RATE_LIMIT

    @property
    def cache_ttl_hours(self) -> int:
        from django.conf import settings as dj
        return dj.SCRAPER_CACHE_TTL_HOURS

    @property
    def common_crawl_index(self) -> str:
        from django.conf import settings as dj
        return dj.SCRAPER_COMMON_CRAWL_INDEX


settings = ScraperConfig()
