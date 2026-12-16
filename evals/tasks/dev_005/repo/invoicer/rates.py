"""Tax rates table: `category = rate` lines, '#' comments allowed."""

RATES_TABLE = """
# category   rate
standard   = 0.20
reduced    = 0.05
zero       = 0
"""


def load_rates(table: str = RATES_TABLE) -> dict:
    rates = {}
    for raw in table.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name, _, value = line.partition("=")
        rates[name.strip()] = float(value.strip())
    return rates
