"""Deterministic checks for one candidate. No calls to other agents."""

import re
import runpy
from collections import Counter
from datetime import timedelta
from fractions import Fraction
from typing import TypedDict

from run_single_agent import DATA, load_inputs

official = runpy.run_path(str(DATA / "selfValidationTool" / "validate.py"))
date, weekday = official["d_of"], official["dow"]
minutes, hours = official["tmin"], official["hours_for"]


class Violation(TypedDict):
    constraint_type: str
    traveler_ids: list[str]
    affected_item_ids: list[str]
    reason: str
    evidence: list[dict]
    suggested_resolution: str


class Check:
    def __init__(self, scenario_id, city):
        data = load_inputs(scenario_id)
        self.scenario = s = data["scenario"]
        self.rules = data["rules"]
        self.city = city
        self.dest = self.rules["destinations"][city]
        self.people = {t["id"]: t for t in s["travelers"]}
        self.catalog = {
            r["id"]: r
            for k in ("transport", "hotels", "activities")
            for r in data[k]
            if r["city"] == city
        }
        start, end = (date(s["trip"][k]) for k in ("start_date", "end_date"))
        self.days = [
            (start + timedelta(days=i)).isoformat()
            for i in range((end - start).days + 1)
        ]
        self.routes = {
            direction: [
                r
                for r in self.catalog.values()
                if r.get("direction") == direction and weekday(date(day)) in r["days"]
            ]
            for direction, day in zip(
                ("outbound", "return"), (self.days[0], self.days[-1])
            )
        }
        self.fees = {
            k: self.rules["documents"][k]["fee_pp_ils"] for k in self.dest["documents"]
        }
        self.local = self.dest["local_transport_pp_per_day"] * len(self.days)
        self.issues: list[Violation] = []
        self.facts = {}

    def fail(self, kind, reason, fix, people=(), items=(), **facts):
        issue = Violation(
            constraint_type=kind,
            traveler_ids=list(people),
            affected_item_ids=list(items),
            reason=reason,
            evidence=[dict(destination=self.city, **facts)],
            suggested_resolution=fix,
        )
        if issue not in self.issues:
            self.issues.append(issue)

    def eligible(self, person, row):
        t = self.people[person]
        return (t["max_steps"] is None or row["steps"] <= t["max_steps"]) and not (
            row.get("category") == "food"
            and t["dietary"] == "vegetarian"
            and not row["vegetarian_ok"]
        )

    def access(self, plan=None):
        choices = {}
        for i, t in self.people.items():
            cap = t["max_steps"]
            choices[i] = [
                k
                for k, r in self.catalog.items()
                if "steps" in r and (cap is None or r["steps"] <= cap)
            ]
        self.facts.update(
            eligible=choices, limits={i: t["max_steps"] for i, t in self.people.items()}
        )
        if plan is None:
            return
        assignments = [
            (h["hotel_id"], room, h["check_in"])
            for h in plan["lodging"]
            for room in h["rooms"]
        ]
        assignments.extend(
            (a["activity_id"], a, d["date"]) for d in plan["days"] for a in d["items"]
        )
        for k, assignment, day in assignments:
            for i in assignment["traveler_ids"]:
                if k not in choices[i]:
                    options = [
                        x
                        for x in choices[i]
                        if x[0] == k[0] and self.eligible(i, self.catalog[x])
                    ]
                    self.fail(
                        "max_steps",
                        "Stair limit exceeded",
                        "Choose an eligible venue or subgroup",
                        [i],
                        [k],
                        date=day,
                        actual_steps=self.catalog[k]["steps"],
                        maximum_steps=self.people[i]["max_steps"],
                        alternatives=options,
                    )

    def documents(self, plan=None):
        s = self.scenario
        if self.city not in s["destinations_allowed"] or (
            s["abroad_only"] and not self.dest["abroad"]
        ):
            self.fail(
                "destination",
                "Destination forbidden",
                "Select an allowed destination",
                allowed=s["destinations_allowed"],
                abroad_only=s["abroad_only"],
            )
        rule = self.dest["passport"]
        need = (
            official["add_months"](
                date(self.days[-1]), rule.get("min_validity_months_after_departure", 0)
            )
            if rule
            else None
        )
        self.facts.update(
            required_expiry=str(need) if need else None,
            fees_per_person=self.fees,
            documents={k: list(self.people) for k in self.fees},
            services={k: [r["id"] for r in rows] for k, rows in self.routes.items()},
        )
        for i, t in self.people.items():
            if need and date(t["passport_expires"]) < need:
                self.fail(
                    "passport",
                    "Passport expires too early",
                    "Change destination or request verified renewal",
                    [i],
                    required=str(need),
                    actual=t["passport_expires"],
                )
        for direction, rows in self.routes.items():
            if not rows:
                self.fail(
                    "service",
                    "No operating service",
                    "Consider another destination",
                    direction=direction,
                )
        if plan is not None:
            self.tickets(plan)
            self.document_coverage(plan)

    def document_coverage(self, plan):
        actual = Counter(
            (d["doc_id"], i) for d in plan["documents"] for i in d["traveler_ids"]
        )
        required = Counter((k, i) for k in self.fees for i in self.people)
        for k, i in sorted(actual.keys() | required.keys()):
            if actual[k, i] != required[k, i]:
                self.fail(
                    "documents",
                    "Document allocation mismatch",
                    "Match destination requirements",
                    [i],
                    [k],
                    required=required[k, i],
                    actual=actual[k, i],
                    fee=self.fees.get(k, 0),
                )

    def tickets(self, plan):
        counts = Counter()
        for tr in plan["transport"]:
            k = tr["transport_id"]
            row = self.catalog[k]
            direction = row["direction"]
            expected = self.days[0 if direction == "outbound" else -1]
            if tr["date"] != expected or row not in self.routes[direction]:
                self.fail(
                    "service",
                    "Wrong date or unavailable service",
                    "Select operating ticket",
                    tr["traveler_ids"],
                    [k],
                    date=tr["date"],
                    expected=expected,
                    days=row["days"],
                )
            counts.update((i, direction) for i in tr["traveler_ids"])
        for i in self.people:
            for direction in self.routes:
                if counts[i, direction] != 1:
                    self.fail(
                        "tickets",
                        "Expected one ticket each way",
                        "Reassign tickets",
                        [i],
                        direction=direction,
                        actual=counts[i, direction],
                    )

    def beds(self, plan):
        count = Counter()
        for h in plan["lodging"]:
            start, end = h["check_in"], h["check_out"]
            if not self.days[0] <= start < end <= self.days[-1]:
                self.fail(
                    "lodging",
                    "Invalid stay",
                    "Check dates",
                    items=[h["hotel_id"]],
                    start=start,
                    end=end,
                )
            for room in h["rooms"]:
                ids = room["traveler_ids"]
                cap = self.rules["room_types"][room["room_type"]]
                if len(ids) > cap:
                    self.fail(
                        "occupancy",
                        "Room over capacity",
                        "Split room",
                        ids,
                        [h["hotel_id"]],
                        capacity=cap,
                    )
                count.update(
                    (i, d) for i in ids for d in self.days[:-1] if start <= d < end
                )
        for i in self.people:
            for d in self.days[:-1]:
                if count[i, d] != 1:
                    self.fail(
                        "beds",
                        "Expected one bed per night",
                        "Adjust room dates",
                        [i],
                        night=d,
                        count=count[i, d],
                    )

    def minimum(self):
        n = len(self.people)
        prices = [
            h["room_price_per_night"]
            for h in self.catalog.values()
            if "room_price_per_night" in h
        ]
        # Relax accessibility and allow the cheapest room of each type at any hotel.
        rooms = [0]
        for size in range(1, n + 1):
            rooms.append(
                min(
                    p[k] + rooms[max(0, size - cap)]
                    for p in prices
                    for k, cap in self.rules["room_types"].items()
                    if k in p
                )
            )
        if not all(self.routes.values()):
            self.fail("service", "No operating service", "Check other destinations")
            return
        fixed = (
            self.local
            + sum(self.fees.values())
            + sum(min(t["price_pp"] for t in rows) for rows in self.routes.values())
        )
        total = fixed * n + rooms[n] * (len(self.days) - 1)
        self.facts.update(
            lower_bound=total,
            fixed_per_person=fixed,
            room_floor_per_night=rooms[n],
            group_limit=self.scenario["group_budget_ils"],
            personal_limits={
                i: t["personal_budget_ils"] for i, t in self.people.items()
            },
        )
        self.limit(total, self.scenario["group_budget_ils"], "minimum", self.people)
        share = min(
            Fraction(p[k], cap)
            for p in prices
            for k, cap in self.rules["room_types"].items()
            if k in p
        )
        for i, t in self.people.items():
            self.limit(
                fixed + int(share * (len(self.days) - 1)),
                t["personal_budget_ils"],
                "personal_minimum",
                [i],
            )

    def savings(self, plan):
        """Same dates and occupancy, subject to later timetable review."""
        alternatives = []
        for tr in plan["transport"]:
            current = self.catalog[tr["transport_id"]]
            for row in self.routes[current["direction"]]:
                delta = (current["price_pp"] - row["price_pp"]) * len(
                    tr["traveler_ids"]
                )
                if delta > 0:
                    alternatives.append(
                        f"Check {row['id']} instead of {current['id']} for {delta} ILS savings; verify transfers"
                    )
        for h in plan["lodging"]:
            current = self.catalog[h["hotel_id"]]
            nights = (date(h["check_out"]) - date(h["check_in"])).days

            def quote(row, nights=nights, h=h):
                return nights * sum(
                    row["room_price_per_night"][room["room_type"]]
                    for room in h["rooms"]
                )

            for row in self.catalog.values():
                if "room_price_per_night" in row and all(
                    self.eligible(i, row)
                    for room in h["rooms"]
                    for i in room["traveler_ids"]
                ):
                    delta = quote(current) - quote(row)
                    if delta > 0:
                        alternatives.append(
                            f"Compare {row['id']} with {current['id']} for {delta} ILS savings"
                        )
        return alternatives

    def limit(self, actual, limit, kind, ids=()):
        if limit is not None and actual > limit:
            self.fail(
                kind,
                "Budget exceeded",
                "Compare cheaper eligible rooms, tickets or destinations",
                ids,
                actual=actual,
                limit=limit,
                difference=actual - limit,
            )

    def costs(self, plan):
        ledger = {
            i: {
                "transport": 0,
                "lodging": 0,
                "activities": 0,
                "documents": sum(self.fees.values()),
                "local_transport": self.local,
            }
            for i in self.people
        }
        for tr in plan["transport"]:
            for i in tr["traveler_ids"]:
                ledger[i]["transport"] += self.catalog[tr["transport_id"]]["price_pp"]
        for h in plan["lodging"]:
            nights = (date(h["check_out"]) - date(h["check_in"])).days
            for room in h["rooms"]:
                price = self.catalog[h["hotel_id"]]["room_price_per_night"][
                    room["room_type"]
                ]
                for i in room["traveler_ids"]:
                    ledger[i]["lodging"] += Fraction(
                        price * nights, len(room["traveler_ids"])
                    )
        for day in plan["days"]:
            for a in day["items"]:
                for i in a["traveler_ids"]:
                    ledger[i]["activities"] += self.catalog[a["activity_id"]][
                        "price_pp"
                    ]
        categories = {
            k: round(sum(row[k] for row in ledger.values()))
            for k in next(iter(ledger.values()))
        }
        personal = {i: round(sum(row.values())) for i, row in ledger.items()}
        return {
            "total": sum(categories.values()),
            "by_category": categories,
            "per_traveler": personal,
        }

    def budget(self, plan):
        self.tickets(plan)
        self.beds(plan)
        self.document_coverage(plan)
        result = self.costs(plan)
        cap = self.scenario["group_budget_ils"]
        self.facts.update(
            result, remaining=cap - result["total"], personal_remaining={}
        )
        self.limit(result["total"], cap, "group_budget", self.people)
        for i, amount in result["per_traveler"].items():
            limit = self.people[i]["personal_budget_ils"]
            self.facts["personal_remaining"][i] = (
                None if limit is None else limit - amount
            )
            self.limit(amount, limit, "personal_budget", [i])
        reported = plan["budget"]
        for field, actual in result.items():
            if field != "total" and field not in reported:
                continue
            expected = {"total": actual} if field == "total" else actual
            values = (
                {"total": reported["total"]} if field == "total" else reported[field]
            )
            for k in sorted(expected.keys() | values.keys()):
                amount = values.get(k, 0)
                if k not in expected or amount != expected[k]:
                    self.fail(
                        "cost",
                        "Incorrect or missing cost",
                        "Recalculate from bookings",
                        [k] if field == "per_traveler" else [],
                        field=k,
                        actual=expected.get(k),
                        reported=amount,
                        difference=expected.get(k, 0) - amount,
                    )
        if any(
            v["constraint_type"] in ("group_budget", "personal_budget")
            for v in self.issues
        ):
            self.facts["savings"] = self.savings(plan)

    def window(self, row):
        transfer = self.dest["transfer_min"]
        if row["direction"] == "outbound":
            return minutes(row["arrive"]) + transfer
        key = (
            "flight_checkin_buffer_min" if row["mode"] == "flight" else "bus_buffer_min"
        )
        return minutes(row["depart"]) - transfer - self.rules["timing"][key]

    def time_options(self, plan, feedback):
        """Offer earliest and latest full slots per day, keeping bookings fixed."""
        affected = {k for v in feedback for k in v["affected_item_ids"]}
        slots = {}
        for day in plan["days"]:
            for item in day["items"]:
                key = item["activity_id"]
                if key not in affected:
                    continue
                if key in slots:
                    raise ValueError("Ambiguous repeated activity. Use full revision.")
                row = self.catalog[key]
                people = set(item["traveler_ids"])
                length = row["duration_min"]
                choices = []
                for d in self.days:
                    dow = weekday(date(d))
                    if dow not in row["days"]:
                        continue
                    left, right = map(minutes, hours(row, dow))
                    for tr in plan["transport"]:
                        if tr["date"] == d and people.intersection(tr["traveler_ids"]):
                            ticket = self.catalog[tr["transport_id"]]
                            if ticket["direction"] == "outbound":
                                left = max(left, self.window(ticket))
                            else:
                                right = min(right, self.window(ticket))
                    fixed = re.search(r"\d\d:\d\d", row["notes"] or "")
                    starts = (
                        [minutes(fixed[0])] if fixed else sorted({left, right - length})
                    )
                    for start in starts:
                        end = start + length
                        if not left <= start < end <= right:
                            continue
                        if any(
                            a["activity_id"] not in affected
                            and people.intersection(a["traveler_ids"])
                            and start < minutes(a["end"])
                            and minutes(a["start"]) < end
                            for other in plan["days"]
                            if other["date"] == d
                            for a in other["items"]
                        ):
                            continue
                        choices.append(
                            {
                                "date": d,
                                "start": f"{start // 60:02}:{start % 60:02}",
                                "end": f"{end // 60:02}:{end % 60:02}",
                            }
                        )
                if not choices:
                    raise ValueError("No suggested slot. Use full revision.")
                slots[key] = choices
        if not slots or set(slots) != affected:
            raise ValueError("Feedback does not identify scheduled activities")
        return slots

    def schedule(self, plan):
        self.tickets(plan)
        self.beds(plan)
        self.access(plan)
        if sorted(d["date"] for d in plan["days"]) != self.days:
            self.fail(
                "days",
                "Expected every date exactly once",
                "Include all dates",
                expected=self.days,
            )
        windows = {}
        for tr in plan["transport"]:
            row = self.catalog[tr["transport_id"]]
            for i in tr["traveler_ids"]:
                windows[i, tr["date"]] = self.window(row)
        seen = []
        for day in plan["days"]:
            d = day["date"]
            dow = weekday(date(d))
            for a in day["items"]:
                k = a["activity_id"]
                r = self.catalog[k]
                ids = a["traveler_ids"]
                start, end = minutes(a["start"]), minutes(a["end"])
                op, cl = hours(r, dow)
                fixed = re.search(r"\d\d:\d\d", r["notes"] or "")
                if (
                    dow not in r["days"]
                    or start < minutes(op)
                    or end > minutes(cl)
                    or (fixed and a["start"] != fixed[0])
                ):
                    self.fail(
                        "hours",
                        "Closed or invalid start",
                        "Use operating hours",
                        ids,
                        [k],
                        date=d,
                        open=op,
                        close=cl,
                        days=r["days"],
                        notes=r["notes"],
                    )
                if end - start < r["duration_min"]:
                    self.fail(
                        "duration",
                        "Too short",
                        "Reserve full duration",
                        ids,
                        [k],
                        actual=end - start,
                        minimum=r["duration_min"],
                    )
                for i in ids:
                    if (
                        r["category"] == "food"
                        and self.people[i]["dietary"] == "vegetarian"
                        and not r["vegetarian_ok"]
                    ):
                        self.fail(
                            "dietary",
                            "Unsuitable meal",
                            "Choose vegetarian option",
                            [i],
                            [k],
                            vegetarian_ok=False,
                        )
                    bound = windows.get((i, d))
                    if bound is not None and (
                        (d == self.days[0] and start < bound)
                        or (d == self.days[-1] and end > bound)
                    ):
                        self.fail(
                            "timing",
                            "Outside travel window",
                            "Move activity",
                            [i],
                            [k],
                            date=d,
                            bound_minutes=bound,
                        )
                    for person, dt, s, e, other in seen:
                        if (person, dt) == (i, d) and start < e and s < end:
                            self.fail(
                                "overlap",
                                "Concurrent assignments",
                                "Reschedule for this person",
                                [i],
                                [other, k],
                                date=d,
                            )
                    seen.append((i, d, start, end, k))
        self.facts["preferences"] = unmet(self, plan)
        for i, wishes in self.facts["preferences"].items():
            for wish in wishes:
                if not any(
                    t["traveler_id"] == i and wish in t["issue"]
                    for t in plan["tradeoffs"]
                ):
                    self.fail(
                        "tradeoff",
                        "Unexplained wish",
                        "Explain decision and reason",
                        [i],
                        wish=wish,
                    )


def unmet(c, plan):
    missing = {}
    for i, t in c.people.items():
        categories = {
            c.catalog[a["activity_id"]]["category"]
            for d in plan["days"]
            for a in d["items"]
            if i in a["traveler_ids"]
        }
        quiet = all(
            c.catalog[h["hotel_id"]]["quiet"]
            for h in plan["lodging"]
            if any(i in r["traveler_ids"] for r in h["rooms"])
        )
        met = {
            "שקט": quiet,
            "טבע": "nature" in categories,
            "חיי לילה": "nightlife" in categories,
        }
        missing[i] = [w for w in t["wishes"] if not met.get(w)]
    return missing


def shape(c, p):
    """Require a complete candidate. Never accept embedded catalogue overrides."""

    def fields(obj, required, optional=""):
        keys = set(required.split())
        if (
            not isinstance(obj, dict)
            or not keys <= obj.keys()
            or obj.keys() - keys - set(optional.split())
        ):
            raise ValueError(
                f"Expected {required}; optional {optional}, got {list(obj) if isinstance(obj, dict) else type(obj)}"
            )
        for name in (
            "transport",
            "lodging",
            "rooms",
            "documents",
            "tradeoffs",
            "days",
            "items",
        ):
            if name in obj and not isinstance(obj[name], list):
                raise ValueError(name)
        for key in ("date", "check_in", "check_out"):
            if key in obj and date(obj[key]).isoformat() != obj[key]:
                raise ValueError(key)
        for key in ("start", "end"):
            if key in obj and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", obj[key]):
                raise ValueError(key)
        if "traveler_ids" in obj:
            ids = obj["traveler_ids"]
            if (
                not isinstance(ids, list)
                or not ids
                or len(set(ids)) != len(ids)
                or set(ids) - c.people.keys()
            ):
                raise ValueError(f"Invalid traveler_ids {ids}")
        for key, prefix in (
            ("activity_id", "A"),
            ("hotel_id", "H"),
            ("transport_id", "T"),
        ):
            if key in obj and (
                obj[key] not in c.catalog or not obj[key].startswith(prefix + "-")
            ):
                c.fail(
                    "grounding",
                    "Unknown ID or wrong city",
                    "Use candidate catalogue",
                    items=[obj[key]],
                    field=key,
                )

    fields(
        p,
        "scenario_id status destination transport lodging days documents budget tradeoffs",
        "traveler_ids",
    )
    if (
        p["scenario_id"] != c.scenario["scenario_id"]
        or p["destination"] != c.city
        or p["status"] != "feasible"
    ):
        raise ValueError(
            "Expected a feasible candidate for this scenario and destination"
        )
    missing = sorted(c.people.keys() - set(p.get("traveler_ids", c.people)))
    if missing:
        c.fail(
            "everyone_travels", "Missing travelers", "Restore all travelers", missing
        )
    for t in p["transport"]:
        fields(t, "transport_id date traveler_ids")
    for d in p["documents"]:
        fields(d, "doc_id traveler_ids")
        if d["doc_id"] not in c.rules["documents"]:
            raise ValueError("Unknown document")
    for h in p["lodging"]:
        fields(h, "hotel_id check_in check_out rooms")
        for r in h["rooms"]:
            fields(r, "room_type traveler_ids")
            if r["room_type"] not in c.rules["room_types"]:
                raise ValueError("Unknown room")
    for d in p["days"]:
        fields(d, "date items")
        for a in d["items"]:
            fields(a, "activity_id start end traveler_ids")
    for t in p["tradeoffs"]:
        fields(t, "traveler_id issue decision reason")
        if t["traveler_id"] not in c.people or not all(
            isinstance(x, str) and x.strip() for x in t.values()
        ):
            raise ValueError("Invalid tradeoff")
    b = p["budget"]
    fields(b, "total", "by_category per_traveler")
    import math

    for n in [
        b["total"],
        *b.get("by_category", {}).values(),
        *b.get("per_traveler", {}).values(),
    ]:
        if type(n) not in (int, float) or not math.isfinite(n):
            raise ValueError("Invalid amount")
