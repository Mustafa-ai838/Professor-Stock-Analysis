"""Shared PSX <-> GICS sector classification helpers for backend screening and stock filtering."""

from __future__ import annotations

GICS_SECTOR_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Materials",
        (
            "cement",
            "fertilizer",
            "chemical",
            "chemicals",
            "paper, board & packaging",
            "paper & board",
            "engineering",
        ),
    ),
    (
        "Consumer Discretionary",
        (
            "textile composite",
            "textile spinning",
            "textile weaving",
            "textile",
            "apparel",
            "woollen",
            "leather & tanneries",
            "synthetic & rayon",
            "automobile assembler",
            "automobile parts & accessories",
            "glass & ceramics",
        ),
    ),
    (
        "Energy",
        (
            "oil & gas exploration companies",
            "oil & gas marketing companies",
            "oil & gas",
            "e&p",
            "refinery",
        ),
    ),
    (
        "Financials",
        (
            "commercial banks",
            "banking",
            "banks",
            "microfinance banks",
            "insurance",
            "inv. banks / inv. cos. / securities cos.",
            "inv. banks / inv. cos. / securities",
            "modarabas",
            "leasing companies",
            "close - end mutual fund",
        ),
    ),
    (
        "Consumer Staples",
        (
            "food & personal care products",
            "sugar & allied industries",
            "tobacco",
            "vanaspati & allied industries",
        ),
    ),
    (
        "Health Care",
        ("pharmaceuticals",),
    ),
    (
        "Industrials",
        (
            "cable & electrical goods",
            "transport",
            "miscellaneous",
        ),
    ),
    (
        "Utilities",
        ("power generation & distribution",),
    ),
    (
        "Real Estate",
        (
            "property",
            "real estate investment trust",
        ),
    ),
    (
        "Technology & Communication",
        ("technology & communication",),
    ),
)

SECTOR_ALIAS_MEMBERS: dict[str, set[str]] = {
    **{group.casefold(): set(members) for group, members in GICS_SECTOR_GROUPS},
    "textile": {
        "textile composite",
        "textile spinning",
        "textile weaving",
        "textile",
        "apparel",
        "woollen",
        "synthetic & rayon",
    },
    "banks": {"commercial banks", "banking", "banks", "microfinance banks"},
    "e&p": {"oil & gas exploration companies"},
    "oil & gas": {"oil & gas exploration companies", "oil & gas marketing companies", "refinery", "oil & gas"},
    "chemicals": {"chemical", "chemicals"},
}

PSX_TO_GICS: dict[str, str] = {
    member: group
    for group, members in GICS_SECTOR_GROUPS
    for member in members
}


def gics_sector_for(psx_sector: str | None) -> str:
    """Map a PSX exchange sector name cleanly to its GICS sector classification."""
    if not isinstance(psx_sector, str):
        return "Miscellaneous"
    norm = psx_sector.strip().casefold()
    if not norm or norm == "unknown":
        return "Miscellaneous"
    if norm in PSX_TO_GICS:
        return PSX_TO_GICS[norm]
    if "cement" in norm or "fertilizer" in norm or "chemical" in norm:
        return "Materials"
    if "textile" in norm or "apparel" in norm or "automobile" in norm or "woollen" in norm or "leather" in norm:
        return "Consumer Discretionary"
    if "bank" in norm or "insurance" in norm or "modaraba" in norm or "leasing" in norm or "securities" in norm:
        return "Financials"
    if "oil" in norm or "refinery" in norm:
        return "Energy"
    if "pharma" in norm:
        return "Health Care"
    if "power" in norm:
        return "Utilities"
    if "property" in norm or "real estate" in norm:
        return "Real Estate"
    if "food" in norm or "sugar" in norm or "tobacco" in norm or "vanaspati" in norm:
        return "Consumer Staples"
    if "technology" in norm or "communication" in norm:
        return "Technology & Communication"
    return "Industrials"


def matches_sector_filter(stock_sector: str | None, selected_filter: str | None) -> bool:
    """Match either an exact PSX sector or a GICS / consolidated sector group cleanly."""
    if not selected_filter or selected_filter in {"All Sectors", "Any Sector", "All"}:
        return True
    if not isinstance(stock_sector, str) or not stock_sector.strip():
        return False
    stock_norm = stock_sector.strip().casefold()
    filter_norm = selected_filter.strip().casefold()
    if stock_norm == filter_norm:
        return True
    members = SECTOR_ALIAS_MEMBERS.get(filter_norm)
    if members is not None:
        return stock_norm in members or gics_sector_for(stock_sector).casefold() == filter_norm
    return False
