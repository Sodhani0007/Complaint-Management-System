from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def normalize_identity_part(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.strip().lower().split())


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint(
            "normalized_name",
            "normalized_strength",
            name="uq_product_normalized_identity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    strength_grade: Mapped[str | None] = mapped_column(String(100))
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_strength: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    batches: Mapped[list["Batch"]] = relationship(back_populates="product", cascade="all, delete-orphan")
