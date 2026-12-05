from pydantic import BaseModel, Field


class WatchlistInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=16)


class HoldingInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=16)
    shares: float = Field(gt=0)
    average_cost: float = Field(gt=0)


class PreferenceInput(BaseModel):
    currency: str | None = Field(default=None, pattern="^(PKR|USD)$")
    email_alerts: bool | None = None
    chart_settings: str | None = None
    favorite_sectors: list[str] | None = None
    favorite_stocks: list[str] | None = None
    sector_returns_settings: dict | None = None
    app_settings: dict | None = None
    screener_results: str | None = None


class WatchlistGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    symbols: list[str] = Field(default_factory=list)


class WatchlistGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    symbols: list[str] | None = None


class PriceAlertCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=24)
    condition: str = Field(default="above", pattern="^(above|below)$")
    target_price: float = Field(gt=0)
    note: str | None = Field(default=None, max_length=240)


class PriceAlertUpdate(BaseModel):
    condition: str | None = Field(default=None, pattern="^(above|below)$")
    target_price: float | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=240)
    is_active: bool | None = None


class FavoriteSectorInput(BaseModel):
    sector: str = Field(min_length=1, max_length=120)
    is_favorite: bool | None = None


class FavoriteStockInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=24)
    is_favorite: bool | None = None


class SectorReturnsSettingsInput(BaseModel):
    kingsOnly: bool | None = None
    topN: str | None = Field(default=None, pattern="^(3|5|all)$")
    updatedAt: int | None = None


class UserImportPayload(BaseModel):
    settings_version: int = 2
    preferences: dict | None = None
    chart_settings: dict | str | None = None
    screener_settings: dict | None = None
    sector_returns_settings: dict | None = None
    app_settings: dict | None = None
    favorite_sectors: list[str] | None = None
    favorite_stocks: list[str] | None = None
    watchlist: list[str] | list[dict] | None = None
    watchlist_groups: list[dict] | None = None
    price_alerts: list[dict] | None = None
    portfolio: list[dict] | None = None
    stock_notes: list[dict] | None = None
    chart_drawings: list[dict] | None = None
