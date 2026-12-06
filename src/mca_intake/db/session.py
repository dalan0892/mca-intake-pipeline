"""Engine and session factory."""

from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from mca_intake.config import get_settings


@lru_cache
def get_engine() -> Engine:
    """One engine per process, built from `DATABASE_URL`.

    SQL parameters are left out of error messages: they can hold email content.
    """
    return create_engine(get_settings().database_url, pool_pre_ping=True, hide_parameters=True)


def get_sessionmaker() -> sessionmaker[Session]:
    """Session factory bound to the process engine; objects stay usable after commit."""
    return sessionmaker(bind=get_engine(), expire_on_commit=False)
