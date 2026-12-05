from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base, utc_now


class WatchlistStock(Base):
    __tablename__ = "watchlist_stocks"
    __table_args__ = (UniqueConstraint("user_id", "stock_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id"))
    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    user: Mapped["User"] = relationship(back_populates="watchlist")
    stock: Mapped["Stock"] = relationship(back_populates="watchlist_entries")


class WatchlistGroup(Base):
    __tablename__ = "watchlist_groups"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    user: Mapped["User"] = relationship(back_populates="watchlist_groups")
    items: Mapped[list["WatchlistGroupItem"]] = relationship(back_populates="group", cascade="all, delete-orphan")


class WatchlistGroupItem(Base):
    __tablename__ = "watchlist_group_items"
    __table_args__ = (UniqueConstraint("group_id", "symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("watchlist_groups.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(24))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    group: Mapped["WatchlistGroup"] = relationship(back_populates="items")


class PriceAlert(Base):
    __tablename__ = "price_alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    condition: Mapped[str] = mapped_column(String(16), default="above")
    target_price: Mapped[float] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(String(240), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    user: Mapped["User"] = relationship(back_populates="price_alerts")


class StockNote(Base):
    __tablename__ = "stock_notes"
    __table_args__ = (UniqueConstraint("user_id", "symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    user: Mapped["User"] = relationship(back_populates="stock_notes")


class PortfolioHolding(Base):
    __tablename__ = "portfolio_holdings"
    __table_args__ = (UniqueConstraint("user_id", "stock_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id"))
    shares: Mapped[float] = mapped_column(Float)
    average_cost: Mapped[float] = mapped_column(Float)

    user: Mapped["User"] = relationship(back_populates="portfolio")
    stock: Mapped["Stock"] = relationship(back_populates="portfolio_entries")


class UserPreference(Base):
    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    currency: Mapped[str] = mapped_column(String(8), default="PKR")
    email_alerts: Mapped[bool] = mapped_column(Boolean, default=False)
    chart_settings: Mapped[str | None] = mapped_column(Text, default="{}", nullable=True)
    favorite_sectors_json: Mapped[str] = mapped_column(Text, default="[]")
    favorite_stocks_json: Mapped[str] = mapped_column(Text, default="[]")
    sector_returns_json: Mapped[str] = mapped_column(Text, default='{"kingsOnly": true, "topN": "all"}')
    app_settings_json: Mapped[str] = mapped_column(Text, default='{"settingsVersion": 2, "openChartWith": "kse100", "lastViewedSymbol": "KSE100", "lastSector": "Any Sector"}')
    screener_results_json: Mapped[str | None] = mapped_column(Text, default=None, nullable=True)
    settings_version: Mapped[int] = mapped_column(Integer, default=2)
    watchlist_seeded: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    user: Mapped["User"] = relationship(back_populates="preferences")


class ScreenerSetting(Base):
    __tablename__ = "screener_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    user: Mapped["User"] = relationship(back_populates="screener_settings")


class MarketSnapshot(Base):
    __tablename__ = "market_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text)
    as_of: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="PSX_LENS")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class SystemJobStatus(Base):
    __tablename__ = "system_job_statuses"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="ok")
    last_success_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_run_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    as_of: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)
