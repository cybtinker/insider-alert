"""Sort a disclosed trade or holding into an investment type.

Every row gets a broad class the page filters on, plus a short kind label:

    stock       listed stocks, stock options, ETFs and mutual funds
    crypto      cryptocurrency held directly, and crypto funds/ETFs (IBIT, ETHA...)
    realestate  REITs, real estate funds and ETFs, and real property
    other       bonds, Treasuries, bank accounts, private funds, business stakes...

The signals, strongest first: the asset-type code a House filer picks ([CT]
cryptocurrency, [RE] REIT, [RP] real property...), the Senate's "Asset Type"
column, the company's SEC industry code (6798 = real estate investment
trusts), a short list of known crypto and real estate fund tickers, and
finally the words in the asset's name. Executive-branch (OGE 278-T) reports
have no type column, so they rely on the last three.
"""
from __future__ import annotations

import re

LABELS = {"stock": "Stocks", "crypto": "Crypto", "realestate": "Real estate", "other": "Other"}

# House Clerk asset-type codes -> (class, kind label).
HOUSE_CODES = {
    "ST": ("stock", ""), "OP": ("stock", "Option"), "EF": ("stock", "ETF"), "MF": ("stock", "Mutual fund"),
    "RS": ("stock", "Restricted stock"), "SA": ("stock", "Stock appreciation right"),
    "CT": ("crypto", "Crypto"),
    "RE": ("realestate", "REIT"), "RP": ("realestate", "Property"),
    "GS": ("other", "Bond"), "CS": ("other", "Corporate bond"), "AB": ("other", "Asset-backed security"),
    "BA": ("other", "Bank account"), "PS": ("other", "Private stock"), "HN": ("other", "Private fund"),
    "HE": ("other", "Private fund"), "OI": ("other", "Investment fund"), "OL": ("other", "Business interest"),
    "MO": ("other", "Business interest"), "FU": ("other", "Futures"), "FE": ("other", "Currency"),
    "PM": ("other", "Precious metals"), "CO": ("other", "Collectibles"), "FA": ("other", "Farm"),
    "IP": ("other", "Intellectual property"), "TR": ("other", "Trust"), "OT": ("other", ""),
}

# Spot crypto funds and ETFs. Crypto companies (COIN, MSTR, miners) stay stocks.
CRYPTO_TICKERS = {
    "IBIT", "FBTC", "GBTC", "BTC", "ARKB", "BITB", "HODL", "BRRR", "EZBC", "BTCO", "BTCW", "DEFI",
    "ETHA", "FETH", "ETHE", "ETH", "ETHW", "CETH", "QETH", "EZET", "ETHV",
    "BITO", "BITX", "BITI", "BTF", "XBTF", "ETHU", "SOLZ", "GSOL", "BSOL", "SSK", "XRPR", "GXRP",
    "OBTC", "BITW", "GDLC", "BTCC", "EBIT",
}
CRYPTO_NAME = re.compile(
    r"\b(bitcoin|ethereum|ether|solana|crypto\s*currency|cryptocurrenc(y|ies)|crypto|dogecoin|litecoin|"
    r"cardano|XRP|stablecoins?|USDC|tether|chainlink|polkadot|avalanche|shiba inu)\b", re.I)
CRYPTO_COMPANY = re.compile(r"\b(Inc|Corp|Corporation|Holdings|plc|Ltd|Mining|Miners?|Depot|Technologies)\b\.?", re.I)

# REIT and real estate fund tickers that don't file with SIC 6798.
REALESTATE_TICKERS = {
    "VNQ", "VNQI", "XLRE", "IYR", "SCHH", "RWR", "USRT", "FREL", "REET", "ICF", "REZ", "INDS", "BBRE",
    "SRET", "RWO", "RWX", "NURE", "PPTY", "REM", "MORT", "KBWY", "VGSIX", "VGSLX", "FRESX", "CSRSX",
}
REALESTATE_NAME = re.compile(
    r"\bREITs?\b|real estate|realty|rental (property|house|home|unit)|residential (property|home)|"
    r"real property|\bcondo(minium)?\b|\bfarm ?land\b|\btimber ?land\b|\bapartments?\b|\bduplex\b|"
    r"\bvacation (home|property)\b|\bundeveloped land\b|\bcommercial (property|building)\b", re.I)

BOND_NAME = re.compile(
    r"\b(bonds?|notes?|treasury|t-?bills?|munis?|municipal|debenture|CD|certificate of deposit|"
    r"money market|due \d|mat(urity)? \d|cusip|rev(enue)?\s+bds?|GO|BDS)\b|\d(\.\d+)?\s?%", re.I)
PRIVATE_NAME = re.compile(r"\b(LP|L\.P\.|LLC|partners|private equity|venture|hedge fund|feeder)\b", re.I)
STOCKISH = re.compile(r"\b(Inc|Corp|Corporation|Co|Company|plc|Ltd|N\.?V|S\.?A|AG|Holdings|Group|"
                      r"common|ordinary|class [ABC]|shares|ADR|ETF|ETN|fund|index|trust)\b\.?", re.I)
SENATE_TYPES = [   # Senate "Asset Type" column, checked in order
    (re.compile(r"crypto", re.I), "crypto", "Crypto"),
    (re.compile(r"real estate|REIT", re.I), "realestate", ""),
    (re.compile(r"option", re.I), "stock", "Option"),
    (re.compile(r"non-public|private", re.I), "other", "Private stock"),
    (re.compile(r"bond|municipal|government|treasur|corporate", re.I), "other", "Bond"),
    (re.compile(r"mutual fund|exchange traded|ETF", re.I), "stock", "Fund"),
    (re.compile(r"stock", re.I), "stock", ""),
]
REIT_SIC = 6798


def classify(asset: str, ticker: str = "", code: str = "", sic: int | None = None) -> tuple[str, str]:
    """Return (class, kind label) for one trade or holding.

    `code` is the House [XX] code or the Senate's asset-type text, `sic` the
    issuer's SEC industry code when we know it."""
    asset, ticker, code = asset or "", (ticker or "").upper(), (code or "").strip()
    named_crypto = bool(CRYPTO_NAME.search(asset))
    # 1. Explicit type the filer chose.
    if code in HOUSE_CODES:
        cls, kind = HOUSE_CODES[code]
        if cls == "stock" and kind in ("", "ETF", "Mutual fund"):
            if sic == REIT_SIC or ticker in REALESTATE_TICKERS:
                return "realestate", "REIT" if kind == "" else "Real estate fund"
            if ticker in CRYPTO_TICKERS:
                return "crypto", "Crypto fund"
        if cls == "other" and code in ("OT", "OI", "HN", "HE", "PS", "TR", "OL", "MO"):
            if REALESTATE_NAME.search(asset):
                return "realestate", "Real estate fund" if code in ("OI", "HN", "HE", "PS", "OT") else "Property"
            if named_crypto:
                return "crypto", "Crypto fund"
        if code == "OT" and not kind:
            return guess(asset, ticker, sic)
        return cls, kind
    if code:
        for rx, cls, kind in SENATE_TYPES:
            if rx.search(code):
                if cls == "stock" and (sic == REIT_SIC or ticker in REALESTATE_TICKERS):
                    return "realestate", "REIT" if not kind else "Real estate fund"
                if cls == "stock" and ticker in CRYPTO_TICKERS:
                    return "crypto", "Crypto fund"
                if cls == "realestate" and not kind:
                    kind = "REIT" if re.search(r"REIT|trust", code + " " + asset, re.I) else "Property"
                return cls, kind
    return guess(asset, ticker, sic)


def guess(asset: str, ticker: str = "", sic: int | None = None) -> tuple[str, str]:
    """No type column: go by ticker, industry code and name."""
    ticker = (ticker or "").upper()
    if ticker in CRYPTO_TICKERS:
        return "crypto", "Crypto fund"
    if sic == REIT_SIC:
        return "realestate", "REIT"
    if ticker in REALESTATE_TICKERS:
        return "realestate", "Real estate fund"
    if CRYPTO_NAME.search(asset) and not CRYPTO_COMPANY.search(asset):
        return "crypto", "Crypto fund" if re.search(r"\b(trust|fund|ETF|ETP|shares)\b", asset, re.I) else "Crypto"
    if REALESTATE_NAME.search(asset):
        if ticker:
            return "realestate", "REIT" if not re.search(r"\b(ETF|fund|index)\b", asset, re.I) else "Real estate fund"
        return "realestate", "Real estate fund" if re.search(r"\b(fund|trust|REIT|LP|LLC|partners)\b", asset, re.I) else "Property"
    if ticker:
        return "stock", ""
    if BOND_NAME.search(asset):
        return "other", "Bond"
    if PRIVATE_NAME.search(asset):
        return "other", "Private fund"
    if re.search(r"\b(credit|debt|BDC|lending|loan)\b", asset, re.I):
        return "other", "Credit fund"
    if STOCKISH.search(asset):
        return "stock", ""
    return "other", ""
