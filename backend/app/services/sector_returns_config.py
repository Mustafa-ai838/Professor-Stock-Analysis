"""Sector definitions and calculated kings/others configuration for PSX Sector Returns."""

import json
from pathlib import Path
from typing import TypedDict


class SectorReturnDef(TypedDict):
    name: str
    site_sectors: tuple[str, ...]
    color: str
    text_color: str
    stocks: tuple[str, ...]
    kings: tuple[str, ...]
    others: tuple[str, ...]
    excluded: tuple[dict[str, str], ...]
    calculated_at: str | None
    method: str | None
    size_basis: dict[str, dict[str, str | float]]


CONFIG_FILE = Path(__file__).resolve().parents[1] / "data" / "sector_kings.json"


def _load_calculated_config() -> dict[str, dict]:
    if not CONFIG_FILE.exists():
        return {}
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


_CALCULATED = _load_calculated_config()


def _sector(name: str, site_sectors: tuple[str, ...], color: str, text_color: str) -> SectorReturnDef:
    item = _CALCULATED.get(name, {})
    return {
        "name": name,
        "site_sectors": site_sectors,
        "color": color,
        "text_color": text_color,
        "stocks": tuple(item.get("stocks", ())),
        "kings": tuple(item.get("kings", ())),
        "others": tuple(item.get("others", ())),
        "excluded": tuple(item.get("excluded", ())),
        "calculated_at": item.get("calculated_at"),
        "method": item.get("method"),
        "size_basis": item.get("size_basis", {}),
    }


SECTOR_RETURN_CONFIG: tuple[SectorReturnDef, ...] = (
    _sector("Banks", ("Commercial Banks", "Banking", "Microfinance Banks"), "#a8c264", "#0f172a"),
    _sector("E&P", ("Oil & Gas Exploration Companies",), "#f07c6a", "#0f172a"),
    _sector("Power", ("Power Generation & Distribution",), "#f7db70", "#0f172a"),
    _sector("Autos", ("Automobile Assembler",), "#e0ca8e", "#0f172a"),
    _sector("Chemical", ("Chemical", "Chemicals"), "#8bd4ca", "#0f172a"),
    _sector("Cement", ("Cement",), "#a3b5bd", "#0f172a"),
    _sector("OMC & Gas", ("Oil & Gas Marketing Companies",), "#f5a551", "#0f172a"),
    _sector("Technology", ("Technology & Communication",), "#baa0db", "#0f172a"),
    _sector("Food / FMCG", ("Food & Personal Care Products",), "#558cb8", "#ffffff"),
    _sector("Fertilizer", ("Fertilizer",), "#7fd47f", "#0f172a"),
    _sector("Refinery", ("Refinery",), "#536373", "#ffffff"),
    _sector("Pharma", ("Pharmaceuticals",), "#82c5f7", "#0f172a"),
    _sector("Textile", ("Textile Composite", "Textile Spinning", "Textile Weaving"), "#e8a1c6", "#0f172a"),
)


SITE_SECTOR_TO_GROUP: dict[str, str] = {
    site_sec.lower(): item["name"]
    for item in SECTOR_RETURN_CONFIG
    for site_sec in item["site_sectors"]
}
