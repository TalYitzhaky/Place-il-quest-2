"""Five-agent LangGraph. No agent-to-agent calls outside the coordinator."""

import json
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from typing import TypedDict

import jsonschema
from langgraph.graph import END, StateGraph

import llm_client
from candidate_search import CONDITIONS, assumptions, menu, proof, rank
from run_single_agent import DATA, SOLUTION, load_inputs, save
from specialist_tools import Check, official, shape
from specialists import AGENTS, ROOT, AgentRequest, ItineraryAgent

STAGE = SOLUTION / "stage4-travel-agent"
ANALYSTS = ("documents", "budget", "accessibility")


class State(TypedDict, total=False):
    sid: str
    data: dict
    turn: int
    version: int
    analyses: dict
    evidence: dict
    menus: dict
    recommendations: dict
    conditional: bool
    targets: list
    proposals: dict
    history: list
    responses: list
    approvals: dict
    vetoes: list
    feedback: list
    trace: list
    errors: list
    result: dict
    status: str


def event(s, agent, action, message):
    s["trace"].append(
        dict(
            step=len(s["trace"]) + 1,
            agent=agent,
            action=action,
            summary=f"v{s['version']} · {message}",
            round=s["turn"],
        )
    )


def explain(city, issues):
    reasons = []
    for v in issues:
        k = v["constraint_type"]
        e = v["evidence"][0]
        if k == "passport":
            reasons.append(
                f"נדרש חידוש דרכון עבור {','.join(v['traveler_ids'])} לפני הנסיעה לתוקף עד {e['required']} לפחות. התוקף הנוכחי עד {e['actual']}"
            )
        elif k == "destination":
            reasons.append("יעד בארץ מחייב אישור לשינוי דרישת הנסיעה לחו״ל")
        elif k in ("minimum", "personal_minimum"):
            reasons.append(
                f"עלות חובה של לפחות {e['actual']} ש״ח מול תקרה של {e['limit']} ש״ח"
            )
        elif k == "service":
            reasons.append("אין שירות תחבורה בתאריך הנדרש")
        else:
            reasons.append(
                f"הפרה מסוג {k} עבור {','.join(v['traveler_ids'])} {','.join(v['affected_item_ids'])}"
            )
    return city + " · " + " / ".join(reasons)


class Model:
    def __init__(
        self, folder, model=None, server="http://127.0.0.1:11434", timeout=900
    ):
        self.folder = Path(folder)
        self.provider, default, self.key = llm_client.settings()
        self.model = model or default
        self.server = server
        self.timeout = timeout
        self.calls = []

    def choose(self, agent, context, options):
        path = (
            STAGE / "travel-agent.md"
            if agent == "travel_agent"
            else ROOT / agent / "agent.md"
        )
        prompt = path.read_text(encoding="utf8").split("```text\n")[1].split("\n```")[0]
        if agent != "travel_agent":
            role = {
                "budget": "budget headroom and low cost",
                "accessibility": "inclusive accessible activities",
                "documents": "minimal administrative restrictions",
                "itinerary": "complete days, shared meals and wishes",
            }[agent]
            prompt = (
                prompt.split("For review")[0].strip()
                + f' In coordinated selection prioritize {role}. Select one supplied option. Return only JSON {{"choice":0}} with a zero-based index.'
            )
        messages = [
            dict(role="system", content=prompt),
            dict(
                role="user",
                content=json.dumps(
                    {"context": context, "options": options},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ),
        ]
        schema = dict(
            type="object",
            properties={"choice": dict(type="integer", enum=list(range(len(options))))},
            required=["choice"],
            additionalProperties=False,
        )
        folder = self.folder / f"{len(self.calls) + 1:02}-{agent}"
        folder.mkdir(parents=True)
        save(folder / "messages.json", messages)
        record = dict(agent=agent, provider=self.provider, requested=self.model)
        self.calls.append(record)
        start = monotonic()
        try:
            actual, raw = llm_client.chat(
                self.provider,
                self.model,
                self.key,
                messages,
                folder,
                ollama_format=schema,
                server=self.server,
                timeout=self.timeout,
                predict=64,
            )
            record["actual"] = actual
            answer = json.loads(raw)
            if (
                not isinstance(answer, dict)
                or set(answer) != {"choice"}
                or type(answer["choice"]) is not int
                or not 0 <= answer["choice"] < len(options)
            ):
                raise ValueError("Invalid model choice")
            return answer["choice"]
        finally:
            record["seconds"] = round(monotonic() - start, 3)


def review_domain(name, q, conditions):
    if not conditions:
        return AGENTS[name]().run(q, tools_only=True)
    # The original scenario remains immutable. The conditional snapshot is scoped to one review.
    from specialists import AgentResponse

    c = assumptions(q.scenario_id, q.destination, conditions)
    shape(c, q.plan)
    if not c.issues:
        AGENTS[name]().evaluate(c, q.plan)
    return AgentResponse(
        name,
        q.request_id,
        q.candidate_id,
        q.plan_version,
        "rejected" if c.issues else "approved",
        [dict(conditional=conditions, results=c.facts)],
        c.issues,
        [v["suggested_resolution"] for v in c.issues],
    )


def verify_response(q, response):
    if any(
        getattr(q, k) != getattr(response, k)
        for k in ("agent", "request_id", "candidate_id", "plan_version")
    ):
        raise ValueError("Stale or mismatched response")
    if response.status not in ("approved", "rejected") or any(
        "error_type" in f for f in response.findings
    ):
        raise RuntimeError(f"{q.agent} failed: {response.findings[-1]}")
    if bool(response.violations) != (response.status == "rejected"):
        raise ValueError("Contradictory specialist response")


def audit(s, city, p, relax):
    if s["vetoes"] or s["approvals"].get(city) != {a: s["version"] for a in AGENTS}:
        raise ValueError("Missing current approvals or outstanding veto")
    jsonschema.validate(p, s["data"]["schema"])
    c = assumptions(s["sid"], city, relax)
    shape(c, p)
    if c.issues or not all(day["items"] for day in p["days"]):
        raise ValueError("Incomplete or ungrounded plan")
    c.documents(p)
    c.schedule(p)
    c.budget(p)
    if c.issues or c.costs(p)["total"] != p["budget"]["total"]:
        raise ValueError(f"Final independent check: {c.issues}")
    return c.costs(p)["per_traveler"]


class TravelAgent:
    def __init__(self, model, verbose=False):
        self.model = model
        self.verbose = verbose
        self.last = {}

    def initialize(self, s):
        s.update(
            data=load_inputs(s["sid"]),
            turn=1,
            version=0,
            analyses={},
            evidence={},
            menus={},
            recommendations={},
            conditional=False,
            targets=[],
            proposals={},
            history=[],
            responses=[],
            approvals={},
            vetoes=[],
            feedback=[],
            trace=[],
            errors=[],
            result={},
            status="running",
        )
        event(s, "travel_agent", "propose", "בדיקת יעדים, תנאי כניסה, עלויות ונגישות")

    def request(self, s, city, name, task, plan=None):
        v = s["version"]
        q = AgentRequest(
            name,
            f"{s['sid']}-{city}-{v}-{name}-{task}",
            s["sid"],
            city,
            v,
            s["turn"],
            task,
            ["scenario", "rules", "transport", "activities", "hotels"]
            + (["plan"] if plan else []),
            city,
            plan=deepcopy(plan),
        )
        conditions = s["menus"][city]["relax"] if s["conditional"] else []
        q.relaxes = conditions.copy()
        event(
            s,
            "travel_agent",
            "propose",
            f"{city} · בקשת {task} עבור {name} · {conditions}",
        )
        r = review_domain(name, q, conditions)
        s["responses"].append(dict(request=asdict(q), response=asdict(r)))
        verify_response(q, r)
        if r.violations:
            event(s, name, "veto", explain(city, r.violations))
        else:
            msg = "אישור לגרסה הנוכחית" if task == "review" else "בדיקה מקדימה תקינה"
            if name == "budget":
                facts = r.findings[0]["results"]
                msg += f" · {facts.get('total', facts.get('lower_bound'))} ש״ח"
            event(
                s, name, "approve" if task == "review" else "propose", f"{city} · {msg}"
            )
        return r

    def analyze(self, s):
        for city in s["data"]["scenario"]["destinations_allowed"]:
            results = {
                name: self.request(s, city, name, "analyze") for name in ANALYSTS
            }
            s["analyses"][city] = {
                k: r.findings[0]["results"] for k, r in results.items()
            }
            blockers = proof(Check(s["sid"], city))
            if any(
                v not in results["documents"].violations + results["budget"].violations
                for v in blockers
            ):
                raise ValueError("Conflicting preliminary evidence")
            s["evidence"][city] = blockers
        s["conditional"] = bool(s["evidence"]) and all(s["evidence"].values())

    def search(self, s):
        for city, blocked in s["evidence"].items():
            if blocked and not s["conditional"]:
                continue
            relax = sorted({CONDITIONS.get(v["constraint_type"], "") for v in blocked})
            if len(relax) > 1 or "" in relax:
                continue
            facts = s["analyses"][city]
            candidates = menu(s["sid"], city, facts["accessibility"]["eligible"], relax)
            if "budget" in relax:
                candidates.sort(key=lambda a: a["summary"]["cost"])
            if candidates:
                s["menus"][city] = dict(relax=relax, options=candidates)
            event(
                s,
                "travel_agent",
                "propose",
                f"{city} · נמצאו {len(candidates)} אפשרויות לבדיקה. הקלות מותנות {relax}",
            )
        if len(s["menus"]) < (2 if s["conditional"] else 1):
            self.unresolved(s)
            return
        for name in ANALYSTS:
            summaries = []
            for city, m in s["menus"].items():
                f = s["analyses"][city][name]
                info = {
                    "budget": lambda: {
                        "floor": f["lower_bound"],
                        "limit": f["group_limit"],
                    },
                    "documents": lambda: {
                        "expiry": f["required_expiry"],
                        "fees": f["fees_per_person"],
                    },
                    "accessibility": lambda: {
                        "eligible_counts": {i: len(a) for i, a in f["eligible"].items()}
                    },
                }[name]()
                for row in m["options"][:2]:
                    summaries.append(
                        dict(
                            city=city,
                            conditions=m["relax"],
                            cost=row["summary"]["cost"],
                            tickets=row["summary"]["tickets"],
                            hotel=row["summary"]["hotel"],
                            **info,
                        )
                    )
            event(s, "travel_agent", "propose", f"בקשת עדיפות מקצועית מ־{name}")
            idx = self.model.choose(
                name, "Recommend a destination for further review", summaries
            )
            city = summaries[idx]["city"]
            s["recommendations"][name] = [city, summaries[idx]["cost"]]
            event(
                s,
                name,
                "propose",
                f"עדיפות לבדיקה של {city} בעלות {summaries[idx]['cost']} ש״ח בכפוף לכל האישורים",
            )

    def select(self, s):
        s["version"] += 1
        s.update(approvals={}, proposals={}, vetoes=[])
        choices = []
        for city, m in s["menus"].items():
            options = [
                x
                for x in m["options"]
                if x["selection"] not in s["history"]
                and x["summary"]["days"] == len(Check(s["sid"], city).days)
            ]
            if options:
                choices.append((city, options))
        choices.sort(key=lambda pair: rank(pair[1][0]["summary"]))
        if len(choices) < (2 if s["conditional"] else 1):
            self.unresolved(s)
            return
        options = [
            dict(**a[0]["summary"], condition=s["menus"][city]["relax"], strategy=style)
            for city, a in choices
            for style in ("coverage", "economy")
        ]
        context = dict(
            recommendations=s["recommendations"],
            round=s["turn"],
            budget=s["data"]["scenario"]["group_budget_ils"],
            story=s["data"]["scenario"]["story"],
            feedback=[v["constraint_type"] for v in s["feedback"]],
            conditional=s["conditional"],
        )
        selected = options[self.model.choose("travel_agent", context, options)]
        first = selected["city"]
        cities = [first]
        if s["conditional"]:
            cities.append(next(city for city, _ in choices if city != first))
        s["targets"] = cities
        for city in cities:
            m = s["menus"][city]
            rows = dict(choices)[city]
            if selected["strategy"] == "economy" or "budget" in m["relax"]:
                rows.sort(
                    key=lambda x: (len(x["summary"]["missed"]), x["summary"]["cost"])
                )
            fewest = min(len(row["summary"]["missed"]) for row in rows)
            m["shortlist"] = [
                row for row in rows if len(row["summary"]["missed"]) == fewest
            ][:3]
        event(
            s,
            "travel_agent",
            "revise" if s["turn"] > 1 else "propose",
            f"בחירה לבדיקת מסלול · {cities} · {selected['strategy']} · משוב {context['feedback']}",
        )

    def propose(self, s):
        for city in s["targets"]:
            m = s["menus"][city]
            action = "revise" if s["turn"] > 1 else "propose"
            options = m["shortlist"]
            event(
                s,
                "travel_agent",
                action,
                f"{city} · בקשה למתכנן לבחור מסלול מתוך {len(options)} הצעות",
            )
            idx = self.model.choose(
                "itinerary",
                dict(
                    city=city,
                    relax=m["relax"],
                    feedback=s["feedback"],
                    recommendations=s["recommendations"],
                ),
                [a["summary"] for a in options],
            )
            selection = options[idx]["selection"]
            s["history"].append(selection)
            c = assumptions(s["sid"], city, m["relax"])
            p = ItineraryAgent().build(c, selection)
            # Explain the shared-hotel choice from the actual accessibility comparison.
            for t in p["tradeoffs"]:
                if t["issue"] != "שקט":
                    continue
                quiet = [
                    r
                    for r in c.catalog.values()
                    if "room_price_per_night" in r and r["quiet"]
                ]
                if quiet and all(
                    not all(c.eligible(i, r) for i in c.people) for r in quiet
                ):
                    chosen = c.catalog[selection["hotel"]]
                    t["decision"] = (
                        f"לינה משותפת במלון {chosen['id']} עם {chosen['steps']} מדרגות"
                    )
                    t["reason"] = "המלונות השקטים אינם נגישים לכל הקבוצה. " + ". ".join(
                        f"במלון {r['id']} יש {r['steps']} מדרגות והמגבלה של {person['name']} היא {person['max_steps']}"
                        for r in quiet
                        for i, person in c.people.items()
                        if not c.eligible(i, r)
                    )
            s["proposals"][city] = p
            event(
                s,
                "itinerary",
                action,
                f"{city} · {len(selection['activities'])} פעילויות · {p['budget']['total']} ש״ח",
            )

    def review(self, s):
        for city, p in s["proposals"].items():
            s["approvals"][city] = {}
            for name in AGENTS:
                r = self.request(s, city, name, "review", p)
                if r.status == "approved":
                    s["approvals"][city][name] = r.plan_version
                else:
                    s["vetoes"].extend(r.violations)

    def revise(self, s):
        if s["turn"] >= 3:
            self.unresolved(s)
            return
        s["feedback"] = deepcopy(s["vetoes"])
        s["turn"] += 1
        s["approvals"] = {}
        event(
            s, "travel_agent", "revise", "ביטול האישורים וריכוז כל ההפרות לתיקון מסלול"
        )

    def unresolved(self, s):
        s["status"] = "unresolved"
        event(
            s,
            "travel_agent",
            "escalate",
            "נדרשת בדיקה אנושית. לא הושגה תוכנית מאושרת במסגרת החיפוש",
        )

    def finish(self, s):
        alternatives = []
        descriptions = []
        if set(s["targets"]) != set(s["proposals"]) or not s["targets"]:
            raise ValueError("Missing proposals")
        for city, p in s["proposals"].items():
            relax = s["menus"][city]["relax"]
            if bool(relax) != s["conditional"]:
                raise ValueError("Unauthorized relaxation")
            personal = audit(s, city, p, relax)
            if relax:
                alt = deepcopy(p)
                alt["relaxes"] = relax
                alt["budget"]["per_traveler"] = personal
                change = explain(city, s["evidence"][city])
                if "budget" in relax:
                    delta = max(
                        0,
                        p["budget"]["total"]
                        - s["data"]["scenario"]["group_budget_ils"],
                    )
                    change += f" · נדרשת תוספת קבוצתית של {delta} ש״ח"
                    for t in s["data"]["scenario"]["travelers"]:
                        cap = t["personal_budget_ils"]
                        if cap is not None and personal[t["id"]] > cap:
                            change += f" ותוספת של {personal[t['id']] - cap} ש״ח לתקרה של {t['name']}"
                alt["condition"] = change
                alternatives.append(alt)
                descriptions.append(f"{change} (עלות {p['budget']['total']} ש״ח)")
        if s["conditional"]:
            cities = s["data"]["scenario"]["destinations_allowed"]
            if len(alternatives) < 2 or not all(
                proof(Check(s["sid"], city)) for city in cities
            ):
                raise ValueError("Incomplete impossibility proof")
            result = dict(
                scenario_id=s["sid"],
                status="infeasible",
                violated_constraints=[
                    explain(city, s["evidence"][city]) for city in cities
                ],
                alternatives=alternatives,
                question_for_human="נועה, איזו חלופה תרצי לאשר בכפוף לתנאים שלה — "
                + " או ".join(descriptions)
                + "?",
            )
        else:
            result = s["proposals"][s["targets"][0]]
        jsonschema.validate(result, s["data"]["schema"])
        failures, warnings = official["check_trip_plan"](
            official["World"](str(DATA / "data")),
            s["data"]["scenario"],
            deepcopy(result),
        )
        if failures:
            raise ValueError(failures)
        if s["conditional"]:
            event(
                s,
                "travel_agent",
                "escalate",
                "כל היעדים נפסלו בתנאים המקוריים. שתי חלופות מותנות ממתינות להחלטת נועה",
            )
        else:
            event(
                s,
                "travel_agent",
                "approve",
                "כל ארבעת המומחים אישרו והבדיקה הסופית עברה",
            )
        trace_errors, _ = official["check_trace"](
            s["trace"], s["data"]["scenario"], result["status"]
        )
        if trace_errors:
            raise ValueError(trace_errors)
        s.update(status=result["status"], result=result)

    def compile(self):
        graph = StateGraph(State)

        def wrap(fn):
            def step(s):
                self.last = s
                if self.verbose:
                    print(s["sid"], fn.__name__, s.get("turn", 1), flush=True)
                fn(s)
                return s

            return step

        for fn in (
            self.initialize,
            self.analyze,
            self.search,
            self.select,
            self.propose,
            self.review,
            self.revise,
            self.finish,
        ):
            graph.add_node(fn.__name__, wrap(fn))
        graph.set_entry_point("initialize")
        for a, b in (
            ("initialize", "analyze"),
            ("analyze", "search"),
            ("propose", "review"),
            ("finish", END),
        ):
            graph.add_edge(a, b)

        def route(next_step):
            return lambda s: END if s["status"] == "unresolved" else next_step

        for a, b in (("search", "select"), ("select", "propose"), ("revise", "select")):
            graph.add_conditional_edges(a, route(b), [END, b])
        graph.add_conditional_edges(
            "review",
            lambda s: "revise" if s["vetoes"] else "finish",
            ["revise", "finish"],
        )
        return graph.compile()

    def run(self, sid):
        self.last = {"sid": sid}
        try:
            return self.compile().invoke({"sid": sid}, config={"recursion_limit": 22})
        except Exception as exc:
            self.last.update(
                status="technical_error",
                result={},
                errors=[f"{type(exc).__name__}: {exc}"],
            )
            return self.last
