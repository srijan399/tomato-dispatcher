from psycopg_pool import AsyncConnectionPool

from backend.core.config import Settings


def connection_options(settings: Settings) -> dict:
    return {
        "host": settings.db_host,
        "port": settings.db_port,
        "dbname": settings.db_name,
        "user": settings.db_user,
        "password": settings.db_password.get_secret_value(),
        "sslmode": settings.db_sslmode,
        "connect_timeout": 5,
    }


def create_pool(settings: Settings) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        kwargs=connection_options(settings),
        min_size=1,
        max_size=10,
        timeout=5,
        open=False,
    )
