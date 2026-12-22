from redis.asyncio import Redis
from redis.asyncio.sentinel import Sentinel

from .settings import Settings


def build_redis(settings: Settings) -> Redis:
    """Redis напряму або через Sentinel (автоматичне виявлення поточного master); TLS за наявності redis_tls_ca."""
    password = settings.redis_password.get_secret_value() if settings.redis_password else None
    tls = {"ssl": True, "ssl_ca_certs": settings.redis_tls_ca} if settings.redis_tls_ca else {}
    if settings.redis_sentinels:
        sentinel = Sentinel(settings.sentinel_list(), socket_timeout=2, sentinel_kwargs=dict(tls))
        return sentinel.master_for(
            settings.redis_master_name,
            username=settings.redis_user or None,
            password=password,
            decode_responses=True,
            socket_timeout=3,
            **tls,
        )
    if settings.redis_url:
        return Redis.from_url(settings.redis_url, decode_responses=True)
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        username=settings.redis_user or None,
        password=password,
        decode_responses=True,
        **tls,
    )
