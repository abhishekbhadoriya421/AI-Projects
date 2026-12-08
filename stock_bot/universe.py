"""What StockBot looks at every day: Indian large caps (about Nifty 100), index ETFs, NSE sector indices
and global cues. Symbols are Yahoo Finance symbols (".NS" = NSE). Any other NSE stock can still be
analysed on demand from the Stock tab (type its NSE symbol)."""

# (NSE symbol, short name, sector)
STOCKS = [
    ("RELIANCE", "Reliance Industries", "Energy"), ("HDFCBANK", "HDFC Bank", "Banks"),
    ("ICICIBANK", "ICICI Bank", "Banks"), ("INFY", "Infosys", "IT"), ("TCS", "TCS", "IT"),
    ("BHARTIARTL", "Bharti Airtel", "Telecom"), ("ITC", "ITC", "FMCG"), ("LT", "Larsen & Toubro", "Infra"),
    ("SBIN", "State Bank of India", "Banks"), ("KOTAKBANK", "Kotak Mahindra Bank", "Banks"),
    ("AXISBANK", "Axis Bank", "Banks"), ("HINDUNILVR", "Hindustan Unilever", "FMCG"),
    ("BAJFINANCE", "Bajaj Finance", "Finance"), ("BAJAJFINSV", "Bajaj Finserv", "Finance"),
    ("M&M", "Mahindra & Mahindra", "Auto"), ("MARUTI", "Maruti Suzuki", "Auto"),
    ("SUNPHARMA", "Sun Pharma", "Pharma"), ("HCLTECH", "HCL Tech", "IT"), ("NTPC", "NTPC", "Power"),
    ("TITAN", "Titan", "Consumer"), ("ULTRACEMCO", "UltraTech Cement", "Materials"),
    ("ASIANPAINT", "Asian Paints", "Consumer"), ("POWERGRID", "Power Grid", "Power"),
    ("ONGC", "ONGC", "Energy"), ("TATASTEEL", "Tata Steel", "Metals"), ("JSWSTEEL", "JSW Steel", "Metals"),
    ("COALINDIA", "Coal India", "Energy"), ("ADANIPORTS", "Adani Ports", "Infra"),
    ("ADANIENT", "Adani Enterprises", "Infra"), ("BEL", "Bharat Electronics", "Defence"),
    ("WIPRO", "Wipro", "IT"), ("TECHM", "Tech Mahindra", "IT"), ("NESTLEIND", "Nestle India", "FMCG"),
    ("GRASIM", "Grasim", "Materials"), ("HINDALCO", "Hindalco", "Metals"), ("CIPLA", "Cipla", "Pharma"),
    ("DRREDDY", "Dr Reddy's", "Pharma"), ("APOLLOHOSP", "Apollo Hospitals", "Healthcare"),
    ("EICHERMOT", "Eicher Motors", "Auto"), ("BAJAJ-AUTO", "Bajaj Auto", "Auto"),
    ("HEROMOTOCO", "Hero MotoCorp", "Auto"), ("TATACONSUM", "Tata Consumer", "FMCG"),
    ("SBILIFE", "SBI Life", "Insurance"), ("HDFCLIFE", "HDFC Life", "Insurance"),
    ("SHRIRAMFIN", "Shriram Finance", "Finance"), ("TRENT", "Trent", "Consumer"),
    ("INDIGO", "InterGlobe Aviation", "Aviation"), ("JIOFIN", "Jio Financial", "Finance"),
    ("ETERNAL", "Eternal (Zomato)", "Consumer"), ("MAXHEALTH", "Max Healthcare", "Healthcare"),
    ("TMPV", "Tata Motors PV", "Auto"),
    # Nifty Next 50 and other large caps
    ("HAL", "Hindustan Aeronautics", "Defence"), ("DMART", "Avenue Supermarts", "Consumer"),
    ("LICI", "LIC", "Insurance"), ("ADANIPOWER", "Adani Power", "Power"), ("ADANIGREEN", "Adani Green", "Power"),
    ("VEDL", "Vedanta", "Metals"), ("HINDZINC", "Hindustan Zinc", "Metals"), ("IOC", "Indian Oil", "Energy"),
    ("BPCL", "BPCL", "Energy"), ("GAIL", "GAIL", "Energy"), ("PFC", "Power Finance Corp", "Finance"),
    ("RECLTD", "REC", "Finance"), ("IRFC", "IRFC", "Finance"), ("BANKBARODA", "Bank of Baroda", "Banks"),
    ("PNB", "Punjab National Bank", "Banks"), ("CANBK", "Canara Bank", "Banks"),
    ("CHOLAFIN", "Cholamandalam Finance", "Finance"), ("MUTHOOTFIN", "Muthoot Finance", "Finance"),
    ("ICICIGI", "ICICI Lombard", "Insurance"), ("ICICIPRULI", "ICICI Pru Life", "Insurance"),
    ("BAJAJHLDNG", "Bajaj Holdings", "Finance"), ("DIVISLAB", "Divi's Labs", "Pharma"),
    ("TORNTPHARM", "Torrent Pharma", "Pharma"), ("ZYDUSLIFE", "Zydus Lifesciences", "Pharma"),
    ("LUPIN", "Lupin", "Pharma"), ("BRITANNIA", "Britannia", "FMCG"), ("DABUR", "Dabur", "FMCG"),
    ("GODREJCP", "Godrej Consumer", "FMCG"), ("MARICO", "Marico", "FMCG"), ("COLPAL", "Colgate-Palmolive", "FMCG"),
    ("UNITDSPR", "United Spirits", "FMCG"), ("VBL", "Varun Beverages", "FMCG"),
    ("PIDILITIND", "Pidilite", "Materials"), ("AMBUJACEM", "Ambuja Cements", "Materials"),
    ("SHREECEM", "Shree Cement", "Materials"), ("DLF", "DLF", "Realty"), ("LODHA", "Lodha Developers", "Realty"),
    ("GODREJPROP", "Godrej Properties", "Realty"), ("SIEMENS", "Siemens", "Capital Goods"),
    ("ABB", "ABB India", "Capital Goods"), ("CGPOWER", "CG Power", "Capital Goods"),
    ("HAVELLS", "Havells", "Capital Goods"), ("POLYCAB", "Polycab", "Capital Goods"),
    ("BHEL", "BHEL", "Capital Goods"), ("CUMMINSIND", "Cummins India", "Capital Goods"),
    ("SOLARINDS", "Solar Industries", "Defence"), ("MAZDOCK", "Mazagon Dock", "Defence"),
    ("TATAPOWER", "Tata Power", "Power"), ("TVSMOTOR", "TVS Motor", "Auto"), ("MOTHERSON", "Samvardhana Motherson", "Auto"),
    ("BOSCHLTD", "Bosch", "Auto"), ("HYUNDAI", "Hyundai Motor India", "Auto"),
    ("LTM", "LTIMindtree", "IT"), ("PERSISTENT", "Persistent Systems", "IT"), ("COFORGE", "Coforge", "IT"),
    ("NAUKRI", "Info Edge", "IT"), ("DIXON", "Dixon Technologies", "Capital Goods"),
    ("INDHOTEL", "Indian Hotels", "Consumer"), ("SWIGGY", "Swiggy", "Consumer"),
    ("INDUSTOWER", "Indus Towers", "Telecom"), ("PAYTM", "Paytm", "Finance"), ("POLICYBZR", "PB Fintech", "Finance"),
]

# Exchange traded funds you can buy on Groww like a stock (core / low-cost building blocks)
ETFS = [
    ("NIFTYBEES", "Nifty 50 ETF", "Index - large cap"),
    ("JUNIORBEES", "Nifty Next 50 ETF", "Index - large/mid"),
    ("MIDCAPETF", "Nifty Midcap 150 ETF", "Index - mid cap"),
    ("BANKBEES", "Bank Nifty ETF", "Index - banks"),
    ("ITBEES", "Nifty IT ETF", "Index - IT"),
    ("MON100", "Nasdaq 100 ETF (US tech)", "International"),
    ("GOLDBEES", "Gold ETF", "Gold"),
    ("SILVERBEES", "Silver ETF", "Silver"),
    ("LIQUIDBEES", "Liquid ETF (parking cash)", "Cash"),
]

INDICES = [
    ("^NSEI", "Nifty 50"), ("^BSESN", "Sensex"), ("^NSEBANK", "Bank Nifty"),
    ("^NSEMDCP50", "Nifty Midcap 50"), ("^INDIAVIX", "India VIX"),
]

SECTOR_INDICES = [
    ("^CNXIT", "IT"), ("^NSEBANK", "Banks"), ("^CNXAUTO", "Auto"), ("^CNXPHARMA", "Pharma"),
    ("^CNXFMCG", "FMCG"), ("^CNXMETAL", "Metals"), ("^CNXREALTY", "Realty"), ("^CNXENERGY", "Energy"),
    ("^CNXPSUBANK", "PSU Banks"), ("^CNXINFRA", "Infra"), ("NIFTY_FIN_SERVICE.NS", "Fin Services"),
]

GLOBAL = [
    ("^GSPC", "S&P 500 (US)"), ("^IXIC", "Nasdaq (US)"), ("^N225", "Nikkei (Japan)"), ("^HSI", "Hang Seng (HK)"),
    ("BZ=F", "Brent crude"), ("GC=F", "Gold (USD)"), ("USDINR=X", "USD/INR"), ("^TNX", "US 10Y yield"),
]

NIFTY = "^NSEI"
VIX = "^INDIAVIX"

SECTOR_OF = {s: sec for s, _, sec in STOCKS}
NAME_OF = {s: n for s, n, _ in STOCKS} | {s: n for s, n, _ in ETFS}


def yahoo(symbol):
    """NSE symbol -> Yahoo symbol. Already-Yahoo symbols (^NSEI, X.BO, BZ=F) pass through."""
    s = symbol.strip().upper()
    if s.startswith("^") or "." in s or "=" in s:
        return s
    return s + ".NS"


def nse(ysym):
    return ysym[:-3] if ysym.endswith(".NS") else ysym
