export interface GicsGroupOption {
  value: string;
  label: string;
  members: string[];
}

export const GICS_SECTOR_GROUPS: GicsGroupOption[] = [
  {
    value: "Materials",
    label: "Materials (Cement, Fertilizer, Chemical, Paper, Engineering)",
    members: ["cement", "fertilizer", "chemical", "chemicals", "paper, board & packaging", "paper & board", "engineering"],
  },
  {
    value: "Consumer Discretionary",
    label: "Consumer Discretionary (Textile, Apparel, Auto, Leather, Glass)",
    members: [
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
    ],
  },
  {
    value: "Textile",
    label: "Textile (All Textile: Composite, Spinning, Weaving, Apparel)",
    members: ["textile composite", "textile spinning", "textile weaving", "textile", "apparel", "woollen", "synthetic & rayon"],
  },
  {
    value: "Energy",
    label: "Energy (E&P, OMC, Refinery)",
    members: ["oil & gas exploration companies", "oil & gas marketing companies", "oil & gas", "e&p", "refinery"],
  },
  {
    value: "Financials",
    label: "Financials (Banks, Insurance, Investment Cos., Modarabas)",
    members: [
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
    ],
  },
  {
    value: "Consumer Staples",
    label: "Consumer Staples (Food, Sugar, Tobacco, Vanaspati)",
    members: ["food & personal care products", "sugar & allied industries", "tobacco", "vanaspati & allied industries"],
  },
  {
    value: "Health Care",
    label: "Health Care (Pharmaceuticals)",
    members: ["pharmaceuticals"],
  },
  {
    value: "Industrials",
    label: "Industrials (Cables, Transport, Miscellaneous)",
    members: ["cable & electrical goods", "transport", "miscellaneous"],
  },
  {
    value: "Utilities",
    label: "Utilities (Power Generation & Distribution)",
    members: ["power generation & distribution"],
  },
  {
    value: "Real Estate",
    label: "Real Estate (Property, REITs)",
    members: ["property", "real estate investment trust"],
  },
  {
    value: "Technology & Communication",
    label: "Technology & Communication",
    members: ["technology & communication"],
  },
];

const GROUP_MAP = new Map<string, string[]>(
  GICS_SECTOR_GROUPS.map((g) => [g.value.toLowerCase(), g.members]),
);

export function gicsSectorFor(psxSector: string | null | undefined): string {
  const s = (psxSector || "").toLowerCase().trim();
  if (!s) return "Miscellaneous";
  for (const grp of GICS_SECTOR_GROUPS) {
    if (grp.value === "Textile") continue;
    if (grp.members.includes(s)) return grp.value;
  }
  if (s.includes("cement") || s.includes("fertilizer") || s.includes("chemical")) return "Materials";
  if (s.includes("textile") || s.includes("apparel") || s.includes("automobile") || s.includes("woollen") || s.includes("leather")) return "Consumer Discretionary";
  if (s.includes("bank") || s.includes("insurance") || s.includes("modaraba") || s.includes("leasing")) return "Financials";
  if (s.includes("oil") || s.includes("refinery")) return "Energy";
  if (s.includes("pharma")) return "Health Care";
  if (s.includes("power")) return "Utilities";
  if (s.includes("property") || s.includes("real estate")) return "Real Estate";
  if (s.includes("food") || s.includes("sugar") || s.includes("tobacco")) return "Consumer Staples";
  if (s.includes("technology") || s.includes("communication")) return "Technology & Communication";
  return "Industrials";
}

export function matchesSectorFilter(stockSector: string | null | undefined, selectedFilter: string | null | undefined): boolean {
  if (!selectedFilter || selectedFilter === "All" || selectedFilter === "All Sectors" || selectedFilter === "Any Sector") {
    return true;
  }
  const s = (stockSector || "").toLowerCase().trim();
  if (!s) return false;
  const f = selectedFilter.toLowerCase().trim();
  if (s === f) return true;
  const members = GROUP_MAP.get(f);
  if (members) {
    return members.includes(s) || gicsSectorFor(s).toLowerCase() === f;
  }
  if (f === "banks") return s.includes("commercial bank") || s === "banking" || s.includes("microfinance bank");
  if (f === "e&p") return s.includes("oil & gas exploration");
  if (f === "oil & gas") return s.includes("oil") || s.includes("gas") || s.includes("refinery");
  if (f === "chemicals") return s === "chemical" || s.includes("chemical");
  if (f === "paper & board") return s.includes("paper");
  if (f === "inv. banks / inv. cos. / securities") return s.includes("inv. bank") || s.includes("securities");
  return s.includes(f);
}
