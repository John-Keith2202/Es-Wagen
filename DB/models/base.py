from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared declarative base for every table in DB/DB.sql.

    Import from here (not from models.py) if you're just registering
    metadata — e.g. alembic/env.py does `from models import Base`.
    """

    pass
