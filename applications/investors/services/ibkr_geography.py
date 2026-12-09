"""País del emisor según ISIN, con excepciones para ADR conocidos."""

ADR_COUNTRY = {"SAP": "DE", "GMAB": "DK", "EVVTY": "SE"}

COUNTRY_INFO = {
    "ES": ("España", "EUR", "Europe"),
    "US": ("Estados Unidos", "USD", "North America"),
    "DE": ("Alemania", "EUR", "Europe"),
    "FR": ("Francia", "EUR", "Europe"),
    "IE": ("Irlanda", "EUR", "Europe"),
    "GB": ("Reino Unido", "GBP", "Europe"),
    "NL": ("Países Bajos", "EUR", "Europe"),
    "CH": ("Suiza", "CHF", "Europe"),
    "DK": ("Dinamarca", "DKK", "Europe"),
    "SE": ("Suecia", "SEK", "Europe"),
    "NO": ("Noruega", "NOK", "Europe"),
    "IT": ("Italia", "EUR", "Europe"),
    "PT": ("Portugal", "EUR", "Europe"),
    "BE": ("Bélgica", "EUR", "Europe"),
    "FI": ("Finlandia", "EUR", "Europe"),
    "JP": ("Japón", "JPY", "Asia Pacific"),
    "CN": ("China", "CNY", "Asia Pacific"),
    "HK": ("Hong Kong", "HKD", "Asia Pacific"),
    "IN": ("India", "INR", "Asia Pacific"),
    "AU": ("Australia", "AUD", "Asia Pacific"),
    "CA": ("Canadá", "CAD", "North America"),
    "BR": ("Brasil", "BRL", "Latin America"),
    "MX": ("México", "MXN", "Latin America"),
}


def country_iso(symbol, isin):
    symbol = (symbol or "").upper()
    if symbol in ADR_COUNTRY:
        return ADR_COUNTRY[symbol]
    if isin and len(isin) == 12 and isin[:2].isascii() and isin[:2].isalpha():
        return isin[:2].upper()
    return None
