"""EIA API v2 identifiers for PJM hourly grid data (Form EIA-930)."""

EIA_BASE_URL = "https://api.eia.gov/v2"
REGION_DATA_ROUTE = "electricity/rto/region-data/data/"
PJM = "PJM"
# D = demand, NG = net generation, TI = total interchange (positive = net outflow)
SERIES_TYPES = ("D", "NG", "TI")
EIA_MAX_PAGE_SIZE = 5000
