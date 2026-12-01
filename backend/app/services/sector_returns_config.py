"""Editable sector definitions, colors, and constituent stock lists for PSX Sector Returns."""

from typing import TypedDict


class SectorReturnDef(TypedDict):
    name: str
    site_sectors: tuple[str, ...]
    color: str
    text_color: str
    stocks: tuple[str, ...]


SECTOR_RETURN_CONFIG: tuple[SectorReturnDef, ...] = (
    {
        "name": "Banks",
        "site_sectors": ("Commercial Banks", "Banking", "Microfinance Banks"),
        "color": "#a8c264",
        "text_color": "#0f172a",
        "stocks": ("MEBL", "UBL", "MCB", "HBL", "BAHL", "NBP", "BAFL", "ABL"),
    },
    {
        "name": "E&P",
        "site_sectors": ("Oil & Gas Exploration Companies",),
        "color": "#f07c6a",
        "text_color": "#0f172a",
        "stocks": ("OGDC", "PPL", "MARI", "POL"),
    },
    {
        "name": "Power",
        "site_sectors": ("Power Generation & Distribution",),
        "color": "#f7db70",
        "text_color": "#0f172a",
        "stocks": ("HUBC", "KEL", "NCPL", "NPL", "KAPCO"),
    },
    {
        "name": "Autos",
        "site_sectors": ("Automobile Assembler",),
        "color": "#e0ca8e",
        "text_color": "#0f172a",
        "stocks": ("MTL", "INDU", "HCAR", "SAZEW", "ATLH", "GHNI", "GAL"),
    },
    {
        "name": "Chemical",
        "site_sectors": ("Chemical", "Chemicals"),
        "color": "#8bd4ca",
        "text_color": "#0f172a",
        "stocks": ("EPCL", "LCI", "LOTCHEM"),
    },
    {
        "name": "Cement",
        "site_sectors": ("Cement",),
        "color": "#a3b5bd",
        "text_color": "#0f172a",
        "stocks": ("LUCK", "FCCL", "MLCF", "DGKC", "KOHC", "CHCC", "BWCL", "PIOC"),
    },
    {
        "name": "OMC & Gas",
        "site_sectors": ("Oil & Gas Marketing Companies",),
        "color": "#f5a551",
        "text_color": "#0f172a",
        "stocks": ("PSO", "SNGP", "APL", "SSGC"),
    },
    {
        "name": "Technology",
        "site_sectors": ("Technology & Communication",),
        "color": "#baa0db",
        "text_color": "#0f172a",
        "stocks": ("SYS", "TRG", "PTC", "AIRLINK", "NETSOL"),
    },
    {
        "name": "Food / FMCG",
        "site_sectors": ("Food & Personal Care Products",),
        "color": "#558cb8",
        "text_color": "#ffffff",
        "stocks": ("NESTLE", "COLG", "UPFL", "MUREB", "NATF", "FCEPL"),
    },
    {
        "name": "Fertilizer",
        "site_sectors": ("Fertilizer",),
        "color": "#7fd47f",
        "text_color": "#0f172a",
        "stocks": ("FFC", "EFERT", "FATIMA", "ENGRO"),
    },
    {
        "name": "Refinery",
        "site_sectors": ("Refinery",),
        "color": "#536373",
        "text_color": "#ffffff",
        "stocks": ("ATRL", "CNERGY", "PRL"),
    },
    {
        "name": "Pharma",
        "site_sectors": ("Pharmaceuticals",),
        "color": "#82c5f7",
        "text_color": "#0f172a",
        "stocks": ("ABOT", "GLAXO", "HALEON", "HINOON", "AGP", "CPHL", "SEARL"),
    },
    {
        "name": "Textile",
        "site_sectors": ("Textile Composite", "Textile Spinning", "Textile Weaving"),
        "color": "#e8a1c6",
        "text_color": "#0f172a",
        "stocks": ("NML", "ILP", "KTML", "GATM"),
    },
)

SITE_SECTOR_TO_GROUP: dict[str, str] = {
    site_sec.lower(): item["name"]
    for item in SECTOR_RETURN_CONFIG
    for site_sec in item["site_sectors"]
}
