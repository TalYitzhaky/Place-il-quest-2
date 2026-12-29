"""Stage 3 independent agents. Run from yourProjectCode."""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

import llm_client
from run_single_agent import SOLUTION, read, save, validate
from specialist_tools import Check, Violation, shape, unmet

ROOT = SOLUTION / "stage3-agents"
PRIORITIES = {
    "cost": "ניתנה עדיפות לשמירת יתרה בתקציב",
    "group": "ניתנה עדיפות לזמן משותף של הקבוצה",
    "pace": "ניתנה עדיפות להשארת זמן פנוי בין הפעילויות",
}


@dataclass
class AgentRequest:
    agent: str
    request_id: str
    scenario_id: str
    candidate_id: str
    plan_version: int
    round: int
    task: str
    input_refs: list[str]
    destination: str
    relaxes: list = field(default_factory=list)
    feedback: list[Violation] = field(default_factory=list)
    plan: dict | None = None
    context: dict = field(default_factory=dict)

    def check(self, name):
        if self.agent != name or not all(
            isinstance(x, str) and x.strip()
            for x in (self.request_id, self.candidate_id, self.destination)
        ):
            raise ValueError("Wrong recipient or missing identifiers")
        if (
            type(self.round) != int
            or not 1 <= self.round <= 3
            or type(self.plan_version) != int
        ):
            raise ValueError("Invalid round/version")
        tasks = (
            ("review", "propose", "revise")
            if name == "itinerary"
            else ("review", "analyze")
        )
        if self.task not in tasks or (
            self.plan_version != 0 if self.task == "analyze" else self.plan_version < 1
        ):
            raise ValueError("Invalid task/version")
        if self.relaxes != []:
            raise ValueError("No relaxation authority in standalone mode")
        if (
            not isinstance(self.input_refs, list)
            or not self.input_refs
            or not all(isinstance(x, str) for x in self.input_refs)
        ):
            raise ValueError("Missing input references")
        if not isinstance(self.context, dict) or not isinstance(self.feedback, list):
            raise TypeError("Invalid context/feedback")
        if self.task in ("review", "revise") and not isinstance(self.plan, dict):
            raise ValueError("Missing plan")
        if self.task in ("analyze", "propose") and self.plan is not None:
            raise ValueError("Use review or revise for an existing plan")
        if self.task == "revise" and (not self.feedback or self.plan_version < 2):
            raise ValueError("Revision requires feedback and a new version")
        for issue in self.feedback:
            if not isinstance(issue, dict) or set(issue) != Violation.__required_keys__:
                raise ValueError("Incomplete feedback")
            for key in ("reason", "constraint_type", "suggested_resolution"):
                if not isinstance(issue[key], str) or not issue[key].strip():
                    raise ValueError("Missing feedback description")
            for key in ("traveler_ids", "affected_item_ids", "evidence"):
                if not isinstance(issue[key], list):
                    raise TypeError("Invalid feedback list")
            if not issue["evidence"] or not all(
                isinstance(x, dict) for x in issue["evidence"]
            ):
                raise ValueError("Missing feedback evidence")


@dataclass
class AgentResponse:
    agent: str
    request_id: str
    candidate_id: str
    plan_version: int
    status: str = "needs_revision"
    findings: list[dict] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    proposal: dict | None = None


def model_schema(payload):
    def obj(**fields):
        return {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        }

    def options(ids):
        return {"type": "string", "enum": list(ids)}

    if "slots" in payload:
        return obj(
            **{
                k: {"type": "integer", "enum": list(range(len(values)))}
                for k, values in payload["slots"].items()
            }
        )
    if "options" in payload:
        return obj(
            priority={"type": "integer", "enum": list(range(len(payload["options"])))}
        )
    members = {
        "type": "array",
        "items": options(t["id"] for t in payload["scenario"]["travelers"]),
        "minItems": 1,
    }
    activity = obj(
        date=options(payload["days"]),
        activity_id=options(a["id"] for a in payload["activities"]),
        start={"type": "string", "pattern": "^[0-2][0-9]:[0-5][0-9]$"},
        traveler_ids=members,
    )
    return obj(
        **{
            k: options(t["id"] for t in rows) for k, rows in payload["services"].items()
        },
        hotel=options(h["id"] for h in payload["hotels"]),
        rooms={
            "type": "array",
            "items": dict(members, maxItems=2),
            "maxItems": len(payload["scenario"]["travelers"]),
        },
        activities={"type": "array", "items": activity, "minItems": 1, "maxItems": 20},
        reason=options(PRIORITIES),
    )


def ask(name, payload):
    prompt = (
        (ROOT / name / "agent.md")
        .read_text(encoding="utf8")
        .split("```text\n")[1]
        .split("\n```")[0]
    )
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]
    with TemporaryDirectory() as folder:
        model, raw = llm_client.chat(
            *llm_client.settings(),
            messages,
            Path(folder),
            ollama_format=model_schema(payload),
        )
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise TypeError("Expected JSON object")
    return result, model


class BaseAgent:
    def run(self, request: AgentRequest, *, tools_only=False) -> AgentResponse:
        q = request
        out = AgentResponse(self.name, q.request_id, q.candidate_id, q.plan_version)
        phase = "input"
        try:
            q.check(self.name)
            c = Check(q.scenario_id, q.destination)
            out.violations = c.issues
            out.findings.append(
                {"task": q.task, "destination": c.city, "results": c.facts}
            )
            generating = q.task in ("propose", "revise")
            plan = q.plan
            if generating:
                if tools_only:
                    raise ValueError("Generation requires an LLM")
                if q.task == "revise" and (
                    plan.get("scenario_id") != q.scenario_id
                    or plan.get("destination") != c.city
                ):
                    raise ValueError(
                        "Previous candidate belongs to a different scenario or destination"
                    )
                scoped = (
                    q.task == "revise" and q.context.get("scope") == "activity_times"
                )
                if scoped:
                    shape(c, plan)
                    payload = {
                        "task": "revise",
                        "slots": c.time_options(plan, q.feedback),
                        "previous": plan["days"],
                        "feedback": q.feedback,
                    }
                else:
                    payload = self.options(c, q)
                phase = "model"
                choice, model = ask(self.name, payload)
                out.findings.append({"model": model})
                phase = "candidate"
                plan = (
                    self.retime(plan, payload["slots"], choice)
                    if scoped
                    else self.build(c, choice)
                )
            if q.task != "analyze":
                phase = "candidate"
                shape(c, plan)
            phase = "tools"
            if not any(v["constraint_type"] == "grounding" for v in c.issues):
                self.evaluate(c, None if q.task == "analyze" else plan)
            if generating and not c.issues:
                audit = validate(c.scenario, deepcopy(plan))
                for error in audit["failures"]:
                    c.fail("official", error, "Revise candidate")
                if not c.issues:
                    out.proposal = plan
            if generating and c.issues:
                c.facts["rejected_candidate"] = plan
            out.recommendations = list(
                dict.fromkeys(v["suggested_resolution"] for v in c.issues)
            )
            out.recommendations.extend(c.facts.get("savings", []))
            if self.name == "accessibility":
                for v in c.issues:
                    for k in v["evidence"][0].get("alternatives", []):
                        suggestion = f"Check {k} for {v['traveler_ids'][0]} as a substitute for {v['affected_item_ids'][0]}"
                        if suggestion not in out.recommendations:
                            out.recommendations.append(suggestion)
            if self.name == "documents" and any(
                v["constraint_type"] == "passport" for v in c.issues
            ):
                out.recommendations.extend(
                    [
                        "Consider another eligible city before asking for renewal",
                        "Ask for proof of renewal before reconsidering this destination",
                    ]
                )
            if self.name == "budget" and q.task == "analyze" and c.issues:
                out.recommendations.extend(
                    [
                        "Compare other destinations before requesting a higher budget",
                        "Report the minimum shortfall for human review",
                    ]
                )
            if not generating and not tools_only:
                phase = "model"
                options = out.recommendations or ["No domain changes indicated"]
                answer, model = ask(
                    self.name,
                    {
                        "task": q.task,
                        "city": c.city,
                        "findings": c.facts,
                        "violations": c.issues,
                        "options": options,
                    },
                )
                n = answer.get("priority")
                if (
                    set(answer) != {"priority"}
                    or type(n) != int
                    or not 0 <= n < len(options)
                ):
                    raise ValueError("Invalid recommendation index")
                out.recommendations = (
                    [options[n]] + [s for s in options if s != options[n]]
                    if out.recommendations
                    else []
                )
                out.findings.append({"model": model, "priority": n})
            out.status = "rejected" if c.issues else "approved"
        except Exception as exc:  # noqa: BLE001 - preserve proven vetoes on provider/tool exceptions
            if phase == "candidate" and isinstance(
                exc, (ValueError, KeyError, TypeError, AttributeError)
            ):
                c.fail("structure", str(exc), "Supply a complete grounded candidate")
            out.status = "rejected" if out.violations else "needs_revision"
            out.findings.append({"error_type": phase, "detail": str(exc)})
        return out


class BudgetAgent(BaseAgent):
    name = "budget"

    def evaluate(self, c, p):
        c.minimum() if p is None else c.budget(p)


class DocumentsAgent(BaseAgent):
    name = "documents"

    def evaluate(self, c, p):
        c.documents(p)


class AccessibilityAgent(BaseAgent):
    name = "accessibility"

    def evaluate(self, c, p):
        c.access(p)


class ItineraryAgent(BaseAgent):
    name = "itinerary"

    def retime(self, plan, slots, choice):
        if set(choice) != set(slots) or any(
            type(i) != int or not 0 <= i < len(slots[k]) for k, i in choice.items()
        ):
            raise ValueError("Invalid time selection")
        result = deepcopy(plan)
        days = {d["date"]: d["items"] for d in result["days"]}
        moved = []
        for items in days.values():
            for item in items.copy():
                key = item["activity_id"]
                if key in choice:
                    items.remove(item)
                    slot = slots[key][choice[key]]
                    item.update(start=slot["start"], end=slot["end"])
                    moved.append((slot["date"], item))
        for d, item in moved:
            days[d].append(item)
        for items in days.values():
            items.sort(key=lambda item: item["start"])
        return result

    def evaluate(self, c, p):
        c.schedule(p)
        c.documents(p)
        c.budget(p)

    def options(self, c, q):
        return {
            "task": q.task,
            "scenario": c.scenario,
            "destination": c.city,
            "services": {
                k: [
                    {
                        "id": r["id"],
                        "price": r["price_pp"],
                        "boundary_minutes": c.window(r),
                    }
                    for r in rows
                ]
                for k, rows in c.routes.items()
            },
            "hotels": [r for r in c.catalog.values() if "room_price_per_night" in r],
            "activities": [
                dict(r, eligible=[i for i in c.people if c.eligible(i, r)])
                for r in c.catalog.values()
                if "category" in r
            ],
            "days": c.days,
            "fees": c.fees,
            "local_per_person": c.local,
            "previous": q.plan,
            "feedback": q.feedback,
            "context": q.context,
        }

    def build(self, c, x):
        if set(x) != {"outbound", "return", "hotel", "rooms", "activities", "reason"}:
            raise ValueError("Invalid selection fields")
        if (
            x["reason"] not in PRIORITIES
            or not isinstance(x["rooms"], list)
            or not isinstance(x["activities"], list)
        ):
            raise ValueError("Invalid booking structure or priority")
        if any(
            not isinstance(group, list) or len(group) not in (1, 2)
            for group in x["rooms"]
        ):
            raise ValueError("Each room must list one or two traveler IDs")
        ids = list(c.people)
        rooms = [
            {"room_type": {1: "single", 2: "double"}[len(group)], "traveler_ids": group}
            for group in x["rooms"]
        ]
        days = {d: [] for d in c.days}
        for item in x["activities"]:
            if set(item) != {"date", "activity_id", "start", "traveler_ids"}:
                raise ValueError("Invalid activity fields")
            d, k, start, people = (
                item[key] for key in ("date", "activity_id", "start", "traveler_ids")
            )
            h, m = map(int, start.split(":"))
            end = h * 60 + m + c.catalog[k]["duration_min"]
            days[d].append(
                {
                    "activity_id": k,
                    "start": start,
                    "end": f"{end // 60:02}:{end % 60:02}",
                    "traveler_ids": people,
                }
            )
        if (
            not any(days.values())
            or not isinstance(x["reason"], str)
            or not x["reason"].strip()
        ):
            raise ValueError("Missing activities or rationale")
        p = {
            "scenario_id": c.scenario["scenario_id"],
            "destination": c.city,
            "status": "feasible",
            "traveler_ids": ids,
            "transport": [
                {"transport_id": x[k], "date": d, "traveler_ids": ids}
                for k, d in zip(("outbound", "return"), (c.days[0], c.days[-1]))
            ],
            "lodging": [
                {
                    "hotel_id": x["hotel"],
                    "check_in": c.days[0],
                    "check_out": c.days[-1],
                    "rooms": rooms,
                }
            ],
            "documents": [{"doc_id": k, "traveler_ids": ids} for k in c.fees],
            "days": [{"date": d, "items": a} for d, a in days.items()],
            "tradeoffs": [],
            "budget": {"total": 0},
        }
        shape(c, p)
        if c.issues:
            raise ValueError("Invalid selection")
        p["budget"] = c.costs(p)
        del p["budget"]["per_traveler"]
        priority = PRIORITIES[x["reason"]]
        group_items = sum(
            len(a["traveler_ids"]) == len(ids) for items in days.values() for a in items
        )
        c.facts["rationale"] = priority
        details = {
            "cost": f"יתרת הקבוצה היא {c.scenario['group_budget_ils'] - p['budget']['total']} ש״ח",
            "group": f"נבחרו {group_items} פעילויות בהרכב מלא",
            "pace": f"נבחרו {len(x['activities'])} פעילויות לאורך {len(days)} ימים",
        }
        explanation = f"{priority}. {details[x['reason']]}."
        p["tradeoffs"] = [
            {
                "traveler_id": i,
                "issue": w,
                "decision": f"המסלול שנבחר אינו מספק את ההעדפה {w}",
                "reason": explanation,
            }
            for i, ws in unmet(c, p).items()
            for w in ws
        ]
        return p


AGENTS = {
    a.name: a for a in (BudgetAgent, DocumentsAgent, AccessibilityAgent, ItineraryAgent)
}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("agent", choices=AGENTS)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--tools-only", action="store_true")
    args = parser.parse_args()
    try:
        request = AgentRequest(
            **read(args.input or ROOT / args.agent / "test_input.json")
        )
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    result = AGENTS[args.agent]().run(request, tools_only=args.tools_only)
    if args.output:
        save(args.output, asdict(result))
    print(json.dumps(asdict(result), indent=2))
    raise SystemExit({"approved": 0, "rejected": 2, "needs_revision": 1}[result.status])
