"""Bounded witness search. Absence of a witness is never a proof."""

import re
from copy import deepcopy
from itertools import product

from specialist_tools import Check, date, hours, minutes, unmet, weekday
from specialists import ItineraryAgent

CONDITIONS = {
    "passport": "passport",
    "destination": "abroad_only",
    "minimum": "budget",
    "personal_minimum": "budget",
}


def proof(c):
    c.documents()
    c.minimum()
    return [
        v for v in c.issues if v["constraint_type"] in set(CONDITIONS) | {"service"}
    ]


def assumptions(sid, city, relax=()):
    """A separate, explicitly hypothetical world. Never edit source facts."""
    c = Check(sid, city)
    if not relax:
        return c
    blockers = proof(Check(sid, city))
    needed = {CONDITIONS.get(v["constraint_type"]) for v in blockers}
    if len(relax) != 1 or set(relax) != needed:
        raise ValueError("Unsupported or unjustified conditional scenario")
    if "abroad_only" in relax:
        if city not in c.scenario["destinations_allowed"] or c.dest["abroad"]:
            raise ValueError("Not a domestic exception")
        c.scenario["abroad_only"] = False
    if "passport" in relax:
        for v in blockers:
            c.people[v["traveler_ids"][0]]["passport_expires"] = v["evidence"][0][
                "required"
            ]
    if "budget" in relax:
        c.scenario["group_budget_ils"] = float("inf")
        for t in c.people.values():
            t["personal_budget_ils"] = None
    return c


def partitions(ids):
    if not ids:
        yield []
        return
    first, *rest = ids
    for size in (2, 1):
        for partner in rest if size == 2 else [None]:
            room = [first, partner] if partner else [first]
            for tail in partitions([i for i in rest if i not in room]):
                yield [room] + tail


def bases(c, eligible):
    """Enumerate shared routes, single-hotel stays and all room partitions."""
    nights = len(c.days) - 1
    hotels = [
        r
        for k, r in c.catalog.items()
        if "room_price_per_night" in r and all(k in eligible[i] for i in c.people)
    ]
    for out, back, h in product(c.routes["outbound"], c.routes["return"], hotels):
        fixed = out["price_pp"] + back["price_pp"] + sum(c.fees.values()) + c.local
        best = None
        for rooms in partitions(list(c.people)):
            costs = {}
            for room in rooms:
                rate = h["room_price_per_night"][
                    "double" if len(room) == 2 else "single"
                ]
                for i in room:
                    costs[i] = fixed + nights * rate / len(room)
            if sum(costs.values()) > c.scenario["group_budget_ils"]:
                continue
            if any(
                t["personal_budget_ils"] is not None
                and costs[i] > t["personal_budget_ils"]
                for i, t in c.people.items()
            ):
                continue
            key = (
                sum(costs.values()),
                sum(
                    costs[i]
                    for i, t in c.people.items()
                    if t["personal_budget_ils"] is not None
                ),
            )
            if not best or key < best[0]:
                best = key, rooms, costs
        if best:
            yield out, back, h, best[1], best[2]


def slot(c, r, d, out, back):
    dow = weekday(date(d))
    if dow not in r["days"]:
        return None
    start, end = map(minutes, hours(r, dow))
    if d == c.days[0]:
        start = max(start, c.window(out))
    if d == c.days[-1]:
        end = min(end, c.window(back))
    fixed = re.search(r"\d\d:\d\d", r["notes"] or "")
    if fixed:
        if minutes(fixed[0]) < start:
            return None
        start = minutes(fixed[0])
    if start + r["duration_min"] > end:
        return None
    return start, start + r["duration_min"]


def activities(c, base, style):
    out, back, h, rooms, spent = base
    spent = spent.copy()
    visits = []
    used = set()
    for d in c.days:
        booked = []
        for category in ("day", "food", "nightlife"):
            options = []
            for k, r in c.catalog.items():
                if "category" not in r or (
                    k in used and (booked or category == "nightlife")
                ):
                    continue
                kind = r["category"]
                if (kind if kind in ("food", "nightlife") else "day") != category:
                    continue
                window = slot(c, r, d, out, back)
                if not window:
                    continue
                start, end = window
                if any(start < e + 30 and end + 30 > s for s, e in booked):
                    continue
                ids = []
                for i, t in c.people.items():
                    if not c.eligible(i, r):
                        continue
                    if kind == "nightlife" and "חיי לילה" not in t["wishes"]:
                        continue
                    cap = t["personal_budget_ils"]
                    if cap is not None and spent[i] + r["price_pp"] > cap:
                        continue
                    ids.append(i)
                if (
                    not ids
                    or sum(spent.values()) + len(ids) * r["price_pp"]
                    > c.scenario["group_budget_ils"]
                ):
                    continue
                benefit = (
                    sum("טבע" in c.people[i]["wishes"] for i in ids)
                    if kind == "nature"
                    else 0
                )
                score = (
                    len(ids) * 100
                    + benefit * 80
                    - r["price_pp"] * (1 if style == "cost" else 0.1)
                    - 500 * (k in used)
                )
                options.append((score, k, start, end, ids))
            if options:
                _, k, start, end, ids = max(options)
                for i in ids:
                    spent[i] += c.catalog[k]["price_pp"]
                used.add(k)
                booked.append((start, end))
                visits.append(
                    dict(
                        date=d,
                        activity_id=k,
                        start=f"{start // 60:02}:{start % 60:02}",
                        traveler_ids=ids,
                    )
                )
    return sorted(visits, key=lambda a: (a["date"], a["start"]))


def menu(sid, city, eligible, relax=()):
    c = assumptions(sid, city, relax)
    choices = []
    for base in bases(c, eligible):
        out, back, hotel, rooms, _ = base
        for style in ("group", "cost"):
            visits = activities(c, base, style)
            if not visits:
                continue
            x = {
                "outbound": out["id"],
                "return": back["id"],
                "hotel": hotel["id"],
                "rooms": rooms,
                "activities": visits,
                "reason": style,
            }
            check = deepcopy(c)
            p = ItineraryAgent().build(check, x)
            check.schedule(p)
            check.documents(p)
            check.budget(p)
            if check.issues:
                continue
            score = summary(c, p)
            if not any(a["summary"] == score for a in choices):
                choices.append(dict(selection=x, summary=score))
    choices.sort(key=lambda a: rank(a["summary"]))
    return choices


def summary(c, p):
    return dict(
        city=c.city,
        cost=p["budget"]["total"],
        days=sum(bool(d["items"]) for d in p["days"]),
        activities=sum(len(d["items"]) for d in p["days"]),
        meals=sum(
            c.catalog[a["activity_id"]]["category"] == "food"
            for d in p["days"]
            for a in d["items"]
        ),
        missed=sum(unmet(c, p).values(), []),
        hotel=p["lodging"][0]["hotel_id"],
        tickets=[t["transport_id"] for t in p["transport"]],
    )


def rank(s):
    return (len(s["missed"]), -s["days"], -s["activities"], -s["meals"], s["cost"])
