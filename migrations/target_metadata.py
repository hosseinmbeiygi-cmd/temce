"""Authoritative ORM metadata collections used by Alembic.

TEMCE has two declarative bases: the application models and the BrsApi
ingestion models. Alembic must compare both collections with the database;
omitting the BrsApi base makes every BrsApi table look like an unmanaged
database object during ``alembic check``.
"""

from __future__ import annotations

import brsapi.models  # noqa: F401  # register BrsApi models
import models  # noqa: F401  # register application models
from brsapi.models.base import BrsApiBase
from models.base import Base

TARGET_METADATA = (Base.metadata, BrsApiBase.metadata)

