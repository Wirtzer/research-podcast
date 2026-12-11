#!/usr/bin/env python3
"""Write today's weather and market snapshot for a Daily Briefing episode.

    python3 live_context.py context.json /path/to/today-context.json [--date YYYY-MM-DD]

Weather comes from the US National Weather Service. Markets come from Yahoo Finance
quotes, with daily index closes from FRED as the fallback. Neither needs a key. A part
that cannot be verified is left out, and the episode says it is unavailable.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
NWS_POINTS = "https://api.weather.gov/points/"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
YAHOO_SOURCE = "Yahoo Finance"
YAHOO_BUDGET = 10
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_SOURCE = "Federal Reserve Bank of St. Louis FRED"
FRED_INDEXES = {"SP500": "S&P 500", "NASDAQCOM": "Nasdaq Composite", "DJIA": "Dow Jones Industrial Average"}
CLOSE_VALUE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,6})?")
QUOTE_SKEW = timedelta(minutes=30)
SUMMARY_LIMIT = 700
OUTPUT_LIMIT = 15_000
MAX_GROUPS, MAX_STOCKS = 20, 40
FETCH_ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError)
UNITS = {"level", "yield", "dollars", "crypto"}

DEFAULT_MARKETS = {
    "indexes": [["S&P 500", "^GSPC"], ["Nasdaq Composite", "^IXIC"],
                ["Dow Jones Industrial Average", "^DJI"], ["Russell 2000", "^RUT"]],
    "signals": [["VIX volatility index", "^VIX", "level"], ["10-year Treasury yield", "^TNX", "yield"],
                ["US crude oil", "CL=F", "dollars"], ["Gold", "GC=F", "dollars"], ["Bitcoin", "BTC-USD", "crypto"]],
    "groups": {
        "Tech stocks": ["XLK", [["Apple", "AAPL"], ["Microsoft", "MSFT"], ["Oracle", "ORCL"], ["Salesforce", "CRM"]]],
        "Chip stocks": ["SOXX", [["Nvidia", "NVDA"], ["Broadcom", "AVGO"], ["AMD", "AMD"], ["TSMC", "TSM"],
                                 ["Micron", "MU"]]],
        "Internet and communication stocks": ["XLC", [["Alphabet", "GOOGL"], ["Meta", "META"], ["Netflix", "NFLX"]]],
        "Consumer spending stocks": ["XLY", [["Amazon", "AMZN"], ["Tesla", "TSLA"], ["Home Depot", "HD"],
                                             ["McDonald's", "MCD"]]],
        "Financial stocks": ["XLF", [["JPMorgan Chase", "JPM"], ["Bank of America", "BAC"], ["Goldman Sachs", "GS"],
                                     ["Visa", "V"]]],
        "Health care stocks": ["XLV", [["Eli Lilly", "LLY"], ["UnitedHealth", "UNH"], ["Johnson & Johnson", "JNJ"],
                                       ["AbbVie", "ABBV"]]],
        "Energy stocks": ["XLE", [["Exxon Mobil", "XOM"], ["Chevron", "CVX"], ["ConocoPhillips", "COP"]]],
        "Industrial stocks": ["XLI", [["Caterpillar", "CAT"], ["GE Aerospace", "GE"], ["Boeing", "BA"]]],
        "Consumer staples stocks": ["XLP", [["Walmart", "WMT"], ["Costco", "COST"], ["Procter & Gamble", "PG"]]],
        "Utility stocks": ["XLU", [["NextEra Energy", "NEE"], ["Duke Energy", "DUK"]]],
        "Real estate stocks": ["XLRE", [["Prologis", "PLD"], ["American Tower", "AMT"]]],
        "Materials stocks": ["XLB", [["Linde", "LIN"], ["Freeport-McMoRan", "FCX"]]],
    },
    "themes": [["Cybersecurity", "CIBR"], ["Software", "IGV"], ["Cloud computing", "SKYY"],
               ["Robotics and AI", "BOTZ"], ["Quantum computing", "QTUM"], ["Magnificent Seven", "MAGS"],
               ["ARK Innovation", "ARKK"], ["Aerospace and defense", "ITA"], ["Biotech", "XBI"],
               ["Regional banks", "KRE"], ["Homebuilders", "XHB"], ["Clean energy", "ICLN"],
               ["Uranium and nuclear", "URA"], ["Airlines", "JETS"]],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def get(url, headers, limit, timeout):
    with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=timeout) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"response from {urlsplit(url).hostname} exceeds size limit")
    return raw


# Weather

# The weather service often last updates the day's forecast the evening before.
FORECAST_PREVIOUS_DAY_FROM = time(12)


def forecast(payload, source, place, day, now):
    """Pick the edition day's daytime period from an NWS forecast issued that day or the evening before."""
    props = payload["properties"]
    issued = datetime.fromisoformat(props["updateTime"])
    earliest = datetime.combine(day - timedelta(days=1), FORECAST_PREVIOUS_DAY_FROM, now.tzinfo)
    if issued.utcoffset() is None or issued > now or issued < earliest:
        raise ValueError("forecast issuance is outside this edition")

    def same_day(period):
        start = datetime.fromisoformat(period["startTime"])
        return start.utcoffset() is not None and start.astimezone(now.tzinfo).date() == day

    period, = (item for item in props["periods"] if item["isDaytime"] is True and same_day(item))
    high, condition = period["temperature"], period["shortForecast"]
    if (type(high) is not int or period["temperatureUnit"] != "F"
            or not isinstance(condition, str) or not 0 < len(condition) <= 150 or not condition.isprintable()):
        raise ValueError("forecast period is incomplete")
    summary = f"{place}: {condition}, with a high near {high} degrees Fahrenheit."
    chance = (period.get("probabilityOfPrecipitation") or {}).get("value")
    if type(chance) is int and 0 <= chance <= 100:
        summary += f" Chance of precipitation: {chance} percent."
    return {"kind": "forecast", "source": source, "as_of": issued.isoformat(), "summary": summary}


def fetch_forecast(weather, user_agent, day, now):
    headers = {"User-Agent": user_agent, "Accept": "application/geo+json"}
    point = f"{weather['latitude']:.4f},{weather['longitude']:.4f}"
    grid = json.loads(get(NWS_POINTS + point, headers, 200_000, 10))
    url = grid["properties"]["forecast"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "api.weather.gov":
        raise ValueError("NWS returned an unexpected forecast address")
    return forecast(json.loads(get(url, headers, 500_000, 10)), url, weather["place"], day, now)


# Markets: Yahoo snapshot


def yahoo_quote(payload):
    meta = payload["chart"]["result"][0]["meta"]
    price, previous, stamp = meta["regularMarketPrice"], meta["previousClose"], meta["regularMarketTime"]
    if (type(price) not in (int, float) or type(previous) not in (int, float) or type(stamp) is not int
            or not math.isfinite(price) or not math.isfinite(previous) or price <= 0 or previous <= 0):
        raise ValueError("Yahoo quote is incomplete")
    return {"price": float(price), "previous": float(previous), "time": stamp}


def fetch_yahoo(symbol, user_agent):
    url = f"{YAHOO}{quote(symbol, safe='')}?range=1d&interval=5m"
    return yahoo_quote(json.loads(get(url, {"User-Agent": user_agent}, 400_000, 4)))


def snapshot_symbols(markets):
    symbols = [symbol for _name, symbol in markets["indexes"]]
    symbols += [symbol for _name, symbol, _unit in markets["signals"]]
    for proxy, members in markets["groups"].values():
        symbols += [proxy, *(symbol for _name, symbol in members)]
    symbols += [symbol for _name, symbol in markets["themes"]]
    return list(dict.fromkeys(symbols))


def fetch_snapshot_quotes(markets, fetch):
    """Fetch every symbol in parallel and keep whatever answered within the time budget."""
    def attempt(symbol):
        try:
            return fetch(symbol)
        except FETCH_ERRORS:
            return None

    pool = ThreadPoolExecutor(16)
    try:
        jobs = {pool.submit(attempt, symbol): symbol for symbol in snapshot_symbols(markets)}
        done, _late = wait(jobs, timeout=YAHOO_BUDGET)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return {jobs[job]: job.result() for job in done if job.result() is not None}


def percent(found):
    return round((found["price"] / found["previous"] - 1) * 100, 2)


def signal_text(name, found, unit):
    if unit == "yield":
        change = found["price"] - found["previous"]
        return f"{name} {found['price']:.2f}% ({change:+.2f} points)"
    dollars = unit in ("dollars", "crypto")
    price = f"${found['price']:,.0f}" if dollars and found["price"] >= 1000 else (
        f"${found['price']:,.2f}" if dollars else f"{found['price']:.2f}")
    since = " since midnight UTC" if unit == "crypto" else ""
    return f"{name} {price} ({percent(found):+.1f}%{since})"


def stamped(quotes, symbol):
    try:
        return datetime.fromtimestamp(quotes[symbol]["time"], EASTERN)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def market_snapshot(quotes, now, markets=DEFAULT_MARKETS):
    """Build the spoken market summary and the analysis the engine uses to pick a lead story.

    The first index sets the session: live during regular hours, otherwise the most recent
    close. Every headline index must come from that same moment. Funds and stocks that do not
    are dropped.
    """
    benchmark_name, benchmark = markets["indexes"][0]
    observed = stamped(quotes, benchmark)
    if observed is None:
        raise ValueError("Yahoo snapshot is missing the benchmark index")
    today = now.astimezone(EASTERN).date()
    if observed > now or observed.weekday() >= 5:
        raise ValueError("Yahoo snapshot time is outside a trading session")
    if observed.date() == today and time(9, 30) <= observed.time() < time(16):
        session = "intraday"
        opened = datetime.combine(today, time(9, 30), EASTERN)
        clock = observed.strftime("%I:%M %p").lstrip("0").replace("AM", "a.m.").replace("PM", "p.m.")
        minutes = int((observed - opened).total_seconds() // 60)
        lead = f"As of {clock} Eastern, {minutes} minutes after the open, compared with the previous close: "
    elif observed.time() >= time(13) and 0 <= (today - observed.date()).days <= 4:
        session = "reported_close"
        lead = f"At the {observed.date().isoformat()} regular-session close, compared with the previous close: "
    else:
        raise ValueError("Yahoo snapshot time is outside a trading session")

    index_stamps = [stamp for _name, symbol in markets["indexes"] if (stamp := stamped(quotes, symbol))]
    full_day = any(stamp.date() == observed.date() and stamp.time() >= time(16) for stamp in index_stamps)
    closing = datetime.combine(observed.date(), time(16) if full_day else time(13), EASTERN)

    def fresh(symbol):
        stamp = stamped(quotes, symbol)
        if stamp is None:
            return False
        if session == "intraday":
            return abs(stamp - observed) <= QUOTE_SKEW
        return stamp.date() == observed.date() and stamp >= closing - timedelta(minutes=1)

    def same_moment(symbol, unit):
        stamp = stamped(quotes, symbol)
        if stamp is None or (unit == "crypto" and session != "intraday"):
            return False
        return stamp.date() == observed.date() and (session != "intraday" or abs(stamp - observed) <= QUOTE_SKEW)

    if not all(fresh(symbol) for _name, symbol in markets["indexes"]):
        raise ValueError("Yahoo headline indexes come from different moments")
    headline = ", ".join(f"{name} {percent(quotes[symbol]):+.2f}%" for name, symbol in markets["indexes"]) + "."
    live = {label: (proxy, [(name, symbol) for name, symbol in members if fresh(symbol)])
            for label, (proxy, members) in markets["groups"].items() if fresh(proxy)}
    groups = sorted(((label, percent(quotes[proxy])) for label, (proxy, _members) in live.items()),
                    key=lambda group: group[1], reverse=True)
    parts = [lead + headline]
    if len(groups) >= 4:
        parts.append("Strongest groups: " + ", ".join(f"{label} {move:+.2f}%" for label, move in groups[:2]) + ".")
        parts.append("Weakest groups: " + ", ".join(f"{label} {move:+.2f}%" for label, move in groups[-2:][::-1]) + ".")
    themes = sorted(((name, percent(quotes[symbol])) for name, symbol in markets["themes"] if fresh(symbol)),
                    key=lambda theme: theme[1], reverse=True)
    rising = [theme for theme in themes[:2] if theme[1] > 0]
    falling = [theme for theme in themes[::-1][:2] if theme[1] < 0]
    if rising:
        parts.append("Theme funds rising most: " + ", ".join(f"{name} {move:+.2f}%" for name, move in rising) + ".")
    if falling:
        parts.append("Theme funds falling most: " + ", ".join(f"{name} {move:+.2f}%" for name, move in falling) + ".")
    signals = [signal_text(name, quotes[symbol], unit) for name, symbol, unit in markets["signals"]
               if same_moment(symbol, unit)]
    if signals:
        parts.append("; ".join(signals) + ".")
    summary = " ".join(parts)
    while len(summary) > SUMMARY_LIMIT and len(parts) > 1:
        parts.pop()
        summary = " ".join(parts)
    as_of = observed.isoformat()
    analysis = {
        "as_of": as_of,
        "benchmark": {"name": benchmark_name, "move_pct": percent(quotes[benchmark])},
        "sectors": [{"name": label, "move_pct": move, "source": YAHOO_SOURCE} for label, move in groups],
        "movers": [{"name": name, "move_pct": percent(quotes[symbol]), "source": YAHOO_SOURCE, "sector": label}
                   for label, (_proxy, members) in live.items() for name, symbol in members],
    }
    return {"session": session, "source": YAHOO_SOURCE, "as_of": as_of, "summary": summary, "analysis": analysis}


# Markets: FRED fallback


def fred_observations(payload, series, start, end):
    lines = csv.reader(payload.decode("ascii").splitlines())
    if next(lines, None) != ["observation_date", series]:
        raise ValueError("FRED close response has an unexpected schema")
    observations = {}
    for raw_day, raw_close in lines:
        session = date.fromisoformat(raw_day)
        if raw_day != session.isoformat() or not start <= session <= end or session in observations:
            raise ValueError("FRED close dates are outside the requested range")
        if raw_close in {"", "."}:
            continue
        if session.weekday() >= 5 or not CLOSE_VALUE.fullmatch(raw_close) or Decimal(raw_close) <= 0:
            raise ValueError("FRED daily close is invalid")
        observations[session] = Decimal(raw_close)
    return observations


def fetch_fred(series, start, end):
    query = urlencode({"cosd": start.isoformat(), "coed": end.isoformat(), "id": series})
    return fred_observations(get(f"{FRED}?{query}", {}, 4096, 7), series, start, end)


def fred_close(day, fetch=fetch_fred):
    """Report the most recent close that all three FRED index series share."""
    start, end = day - timedelta(days=8), day - timedelta(days=1)
    with ThreadPoolExecutor(len(FRED_INDEXES)) as pool:
        values = dict(zip(FRED_INDEXES, pool.map(lambda series: fetch(series, start, end), FRED_INDEXES)))
    shared = sorted(set.intersection(*(set(rows) for rows in values.values())))
    if len(shared) < 2:
        raise ValueError("FRED indices do not share two recent sessions")
    previous, session = shared[-2:]
    if not 1 <= (day - session).days <= 4:
        raise ValueError("FRED most recent close is too old for this edition")
    changes = ", ".join(
        f"{name} {(values[series][session] / values[series][previous] - 1) * 100:+.2f}%"
        for series, name in FRED_INDEXES.items()
    )
    cutoff = datetime.combine(session, time(23, 59, 59), EASTERN)
    return {"session": "reported_close", "source": FRED_SOURCE, "as_of": cutoff.isoformat(),
            "summary": f"At the {session.isoformat()} regular-session close, {changes}, "
                       f"compared with the {previous.isoformat()} close."}


# Configuration and output


def pairs(rows, name, width=2):
    if not isinstance(rows, list) or not all(
            isinstance(row, list) and len(row) == width and all(isinstance(cell, str) and cell for cell in row)
            for row in rows):
        raise ValueError(f"markets.{name} must be a list of [{', '.join(['name', 'symbol', 'unit'][:width])}] rows")
    return rows


def load_config(raw):
    """Validate the context config; unknown keys are rejected so typos are not ignored."""
    config = json.loads(raw)
    unknown = set(config) - {"timezone", "user_agent", "weather", "markets"}
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(sorted(unknown))}")
    zone = ZoneInfo(config.get("timezone", "America/Los_Angeles"))
    agent = config.get("user_agent")
    if not isinstance(agent, str) or not agent.strip() or not agent.isprintable():
        raise ValueError("set user_agent to an app name and contact, as the NWS asks")
    weather = config.get("weather")
    if weather is not None:
        if (not isinstance(weather, dict) or not isinstance(weather.get("place"), str) or not weather["place"].strip()
                or not all(type(weather.get(axis)) in (int, float) for axis in ("latitude", "longitude"))):
            raise ValueError("weather needs place, latitude and longitude")
    markets = config.get("markets", True)
    if markets is True:
        markets = DEFAULT_MARKETS
    elif markets is not False:
        markets = {**DEFAULT_MARKETS, **markets}
        pairs(markets["indexes"], "indexes")
        if not markets["indexes"]:
            raise ValueError("markets.indexes needs at least one index; the first is the benchmark")
        pairs(markets["themes"], "themes")
        if any(unit not in UNITS for _name, _symbol, unit in pairs(markets["signals"], "signals", 3)):
            raise ValueError(f"signal units are {', '.join(sorted(UNITS))}")
        groups = markets["groups"]
        if not isinstance(groups, dict) or len(groups) > MAX_GROUPS or not all(
                isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                for value in groups.values()):
            raise ValueError(f"markets.groups maps up to {MAX_GROUPS} labels to [fund symbol, stocks]")
        if sum(len(pairs(stocks, "groups stocks")) for _proxy, stocks in groups.values()) > MAX_STOCKS:
            raise ValueError(f"markets.groups may name up to {MAX_STOCKS} stocks in total")
    return {"timezone": zone, "user_agent": agent, "weather": weather, "markets": markets}


def collect(config, day, now, *, fetch_quote=None, fetch_weather=fetch_forecast, fetch_close=fred_close):
    result = {"date": day.isoformat()}
    notes = []
    if config["weather"] is not None:
        try:
            result["weather"] = fetch_weather(config["weather"], config["user_agent"], day, now)
        except (*FETCH_ERRORS, AttributeError) as error:
            notes.append(f"weather: {type(error).__name__}: {error}"[:200])
    if config["markets"]:
        fetch = fetch_quote or (lambda symbol: fetch_yahoo(symbol, config["user_agent"]))
        try:
            result["markets"] = market_snapshot(fetch_snapshot_quotes(config["markets"], fetch), now,
                                                config["markets"])
        except FETCH_ERRORS as error:
            notes.append(f"Yahoo snapshot: {type(error).__name__}: {error}"[:200])
            try:
                result["markets"] = fetch_close(day)
            except FETCH_ERRORS as error:
                notes.append(f"FRED: {type(error).__name__}: {error}"[:200])
    if notes:
        result["notes"] = notes
    return fit(result)


def encode(result):
    return json.dumps(result, indent=1).encode()


def fit(result):
    """Keep the file under the engine's 16 KB read limit by dropping the smallest movers first."""
    movers = (result.get("markets") or {}).get("analysis", {}).get("movers")
    while len(encode(result)) > OUTPUT_LIMIT and movers:
        movers.remove(min(movers, key=lambda row: abs(row["move_pct"])))
    return result


def keep_earlier(result, path):
    """Keep a part fetched earlier today when this run could not fetch it again."""
    try:
        earlier = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return result
    if not isinstance(earlier, dict) or earlier.get("date") != result["date"]:
        return result
    kept = {part: earlier[part] for part in ("weather", "markets")
            if part not in result and isinstance(earlier.get(part), dict)}
    if not kept:
        return result
    notes = result.get("notes", []) + [f"kept the earlier {part}" for part in kept]
    return fit({**result, **kept, "notes": notes})


def atomic_write(path, data):
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path, help="the newsletter_context path in your podcast config")
    parser.add_argument("--date", help="edition date, default today in the configured timezone")
    args = parser.parse_args()
    try:
        config = load_config(args.config.read_bytes())
        now = datetime.now(config["timezone"])
        day = date.fromisoformat(args.date) if args.date else now.date()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"config: {error}", file=sys.stderr)
        return 2
    result = keep_earlier(collect(config, day, now), args.output)
    try:
        atomic_write(args.output, encode(result))
    except OSError as error:
        print(f"output: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"date": result["date"], "weather": "weather" in result,
                      "markets": (result.get("markets") or {}).get("source"),
                      "session": (result.get("markets") or {}).get("session"),
                      "notes": result.get("notes", [])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
