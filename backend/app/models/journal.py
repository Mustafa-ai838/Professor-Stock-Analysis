from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base, utc_now


class JournalSettings(Base):
    __tablename__ = "journal_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    capital: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk_fixed_rs: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class JournalOption(Base):
    __tablename__ = "journal_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    list_type: Mapped[str] = mapped_column(String(30))
    label: Mapped[str] = mapped_column(String(100))
    category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    archived: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class JournalTrade(Base):
    __tablename__ = "journal_trades"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    trade_no: Mapped[str] = mapped_column(String(10))
    buy_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sell_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    symbol: Mapped[str] = mapped_column(String(20))
    sector: Mapped[str | None] = mapped_column(String(100), nullable=True)
    style: Mapped[str | None] = mapped_column(String(50), nullable=True)
    reason_enter: Mapped[str | None] = mapped_column(String(100), nullable=True)
    confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason_exit: Mapped[str | None] = mapped_column(String(100), nullable=True)
    current_price_manual: Mapped[float | None] = mapped_column(Float, nullable=True)
    charges: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_remark: Mapped[str | None] = mapped_column(String(100), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class JournalMistake(Base):
    __tablename__ = "journal_mistakes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    trade_no: Mapped[str | None] = mapped_column(String(10), nullable=True)
    mistake: Mapped[str] = mapped_column(Text)
    learning: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class JournalChartImage(Base):
    __tablename__ = "journal_chart_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    trade_id: Mapped[int] = mapped_column(ForeignKey("journal_trades.id"))
    kind: Mapped[str] = mapped_column(String(10))
    image_bytes: Mapped[bytes] = mapped_column(LargeBinary)
    mime_type: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    __table_args__ = (UniqueConstraint("trade_id", "kind", name="uq_trade_kind"),)