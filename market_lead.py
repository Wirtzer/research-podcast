"""Select a news lead from a single, sourced market snapshot."""

from datetime import datetime
from statistics import median


def _shape(value, label, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ValueError(f"invalid market {label}")


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError(f"invalid market {label}")
    return value.strip()


def _percent(value, label):
    if type(value) not in (float, int) or not -100 <= value <= 10_000:
        raise ValueError(f"invalid market {label}")
    return value


def _instant(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.utcoffset() is not None:
            return stamp
    except (AttributeError, ValueError):
        pass
    raise ValueError("market analysis requires a timezone-aware timestamp")


def _observations(rows, label, limit, validate_source, *, stocks=False):
    if not isinstance(rows, list) or len(rows) > limit:
        raise ValueError(f"invalid market {label} list")
    observations = {}
    for row in rows:
        _shape(row, label, ("name", "move_pct", "source"),
               ("sector", "contribution_pp", "reported_index_driver", "catalyst") if stocks else ())
        name = _text(row["name"], f"{label} name", 48)
        if name.casefold() in observations:
            raise ValueError(f"duplicate market {label}")
        quote = {"name": name, "move_pct": _percent(row["move_pct"], f"{label} move"),
                 "source": validate_source(row["source"], label)}
        if "sector" in row:
            quote["sector"] = _text(row["sector"], "sector name", 48)
        if "contribution_pp" in row:
            contribution = _percent(row["contribution_pp"], "index contribution")
            if contribution * quote["move_pct"] < 0 or abs(contribution) > abs(quote["move_pct"]):
                raise ValueError("market index contribution disagrees with its stock move")
            quote["contribution_pp"] = contribution
        if "reported_index_driver" in row:
            if type(row["reported_index_driver"]) is not bool:
                raise ValueError("invalid reported market index driver")
            quote["reported_index_driver"] = row["reported_index_driver"]
        if "catalyst" in row:
            event = row["catalyst"]
            _shape(event, "catalyst", ("summary", "source"))
            quote["catalyst"] = {"summary": _text(event["summary"], "catalyst summary", 90),
                                 "source": validate_source(event["source"], "catalyst")}
        observations[name.casefold()] = quote
    return observations


def _sector_candidates(movers, proxies, direction, threshold):
    groups = {}
    for stock in movers:
        if group := stock.get("sector"):
            groups.setdefault(group.casefold(), []).append(stock)
    for label, members in groups.items():
        aligned = [stock for stock in members if direction * stock["move_pct"] > 0]
        proxy = proxies.get(label)
        proxy_move = direction * proxy["move_pct"] if proxy else 0
        if proxy_move < 0 or len(aligned) * 2 <= len(members):
            continue
        if len(aligned) < (2 if proxy_move >= threshold else 3):
            continue
        strength = max(proxy_move, median(direction * stock["move_pct"] for stock in aligned))
        if strength >= threshold:
            contribution = None
            if all("contribution_pp" in stock for stock in members):
                contribution = sum(direction * stock["contribution_pp"] for stock in members)
            yield {"label": proxy["name"] if proxy else members[0]["sector"], "members": aligned,
                   "breadth": len(aligned) / len(members), "strength": strength,
                   "contribution": contribution, "proxy": proxy}


def _examples(stocks):
    compare_contributions = all("contribution_pp" in stock for stock in stocks)

    def impact(stock):
        contribution = abs(stock.get("contribution_pp", 0))
        return (contribution if compare_contributions else 0, bool(stock.get("reported_index_driver")),
                contribution, abs(stock["move_pct"]), stock["name"].casefold())

    first = max(stocks, key=impact)
    others = [stock for stock in stocks if stock is not first]
    if not others:
        return [first]
    second = max(others, key=lambda stock: (bool(stock.get("catalyst")), *impact(stock)))
    return [first, second]


def _stock_sentence(stock):
    move = "fell" if stock["move_pct"] < 0 else "rose"
    line = f"{stock['name']} {move} {abs(stock['move_pct']):.1f}".removesuffix(".0") + " percent"
    if event := stock.get("catalyst"):
        line += " after " + event["summary"].rstrip(".")
    return line + "."


def select_market_lead(analysis, *, as_of, source, validate_source):
    _shape(analysis, "analysis", ("as_of", "benchmark", "movers"), ("sectors",))
    if _instant(analysis["as_of"]) != _instant(as_of):
        raise ValueError("market analysis belongs to a different snapshot")
    benchmark = analysis["benchmark"]
    _shape(benchmark, "benchmark", ("name", "move_pct"))
    benchmark = {"name": _text(benchmark["name"], "benchmark name", 48),
                 "move_pct": _percent(benchmark["move_pct"], "benchmark move")}
    movers = list(_observations(analysis["movers"], "mover", 40, validate_source, stocks=True).values())
    proxies = _observations(analysis.get("sectors", []), "sector proxy", 20, validate_source)
    change = benchmark["move_pct"]
    if change == 0:
        return None
    direction = 1 if change > 0 else -1
    sectors = list(_sector_candidates(movers, proxies, direction, max(0.5, abs(change))))
    if sectors:
        compare_contributions = all(sector["contribution"] is not None for sector in sectors)
        sector = max(sectors, key=lambda group: (
            group["contribution"] if compare_contributions else 0,
            any(stock.get("reported_index_driver") for stock in group["members"]),
            group["breadth"], group["strength"], group["label"].casefold(),
        ))
        examples = _examples(sector["members"])
        label = sector["label"]
        line = f"{label} {'are under pressure' if direction < 0 else 'are gaining'}."
        selection = {"kind": "sector", "label": label, "examples": examples,
                     "method": "index contribution and breadth" if compare_contributions else "peer breadth",
                     "benchmark": benchmark, "sector_proxy": sector["proxy"]}
    else:
        standout = [stock for stock in movers if direction * stock["move_pct"] > 0 and
                    (abs(stock["move_pct"]) >= 8 or stock.get("reported_index_driver") or
                     abs(stock.get("contribution_pp", 0)) >= abs(change) / 4)]
        if not standout:
            return None
        examples = _examples(standout)[:1]
        line = f"{examples[0]['name']} stood out."
        selection = {"kind": "stock", "label": examples[0]["name"], "examples": examples,
                     "method": "stock move or reported index impact", "benchmark": benchmark}
    summary = " ".join([line, *map(_stock_sentence, examples)])
    return {"summary": summary, "source": validate_source(source, "market analysis"), "selection": selection}
