/** Labels of the «Mercati» page. */

export const INDEX_LABELS: Record<string, string> = {
  SP500: "S&P 500",
  NDX: "NASDAQ-100",
  FTSEMIB: "FTSE MIB",
  DAX: "DAX 40",
  CAC40: "CAC 40",
  MDAX: "MDAX",
  SP400: "S&P MidCap 400",
  SP600: "S&P SmallCap 600",
  SDAX: "SDAX",
  FTSEMID: "FTSE Italia Mid Cap",
  AEX: "AEX",
  IBEX35: "IBEX 35",
  SMI: "SMI",
  OMXS30: "OMX Stockholm 30",
  OMXC25: "OMX Copenhagen 25",
  OMXH25: "OMX Helsinki 25",
  OBX: "OBX",
  BEL20: "BEL 20",
  PSI: "PSI",
  ISEQ20: "ISEQ 20",
};

export const QUICK_LABELS = {
  portfolio: "In portafoglio",
  watchlist: "Nelle watchlist degli agenti",
  favorites: "Preferiti",
  followed: "Seguiti in tempo reale",
  strategy: "Usati da strategie",
  signal: "Con segnale attivo",
  recent: "Aggiunti di recente",
} as const;

export const UNSECTORED = "Senza settore";

export const DEFAULT_UNIVERSES = [
  { code: "ALL", label: "Tutto il catalogo" },
  { code: "SP500", label: "S&P 500" },
  { code: "NDX", label: "NASDAQ-100" },
  { code: "FTSEMIB", label: "FTSE MIB" },
  { code: "DAX", label: "DAX 40" },
  { code: "CAC40", label: "CAC 40" },
  { code: "MDAX", label: "MDAX" },
  { code: "CRYPTO", label: "Crypto" },
  { code: "MINE", label: "Watchlist e posizioni" },
];

/** Exchanges by their readable name (unknown codes are shown as they are). */
export const MARKET_LABELS: Record<string, string> = {
  NASDAQ: "Nasdaq",
  NYSE: "NYSE",
  MTA: "Borsa Italiana",
  XETRA: "Xetra",
  EURONEXT_PARIS: "Euronext Parigi",
  EURONEXT_AMSTERDAM: "Euronext Amsterdam",
  EURONEXT_BRUSSELS: "Euronext Bruxelles",
  LSE: "Londra",
  SIX: "SIX Zurigo",
  BME: "Madrid",
  CRYPTO: "Crypto",
  FX: "Cambi",
};

export const marketLabel = (code: string) => MARKET_LABELS[code] ?? code.replace(/_/g, " ");

export const LIQUIDITY_LABELS = {
  high: "Alta",
  mid: "Media",
  low: "Bassa",
  none: "Non disponibile",
} as const;
