"""Shared metadata and identifier defaults for persisted models."""

from uuid import uuid4

from sqlalchemy.orm import declarative_base


Base = declarative_base()


def generate_uuid() -> str:
    return str(uuid4())
