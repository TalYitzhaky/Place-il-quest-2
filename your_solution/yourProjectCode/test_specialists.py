"""Offline tests. All model choices are mocked and use temporary in-memory candidates."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from specialists import (
    AGENTS,
    ROOT,
    AgentRequest,
    Check,
    ItineraryAgent,
    read,
    validate,
)


def selection():
    return dict(
        outbound="T-ETH-F1",
        hotel="H-ETH-1",
        rooms=[["noa", "dana"], ["itai", "ran"], ["yael"]],
        activities=[
            {
                "date": "2027-03-12",
                "activity_id": "A-ETH-01",
                "start": "09:00",
                "traveler_ids": ["noa", "dana"],
            },
            {
                "date": "2027-03-13",
                "activity_id": "A-ETH-07",
                "start": "20:30",
                "traveler_ids": ["itai"],
            },
        ],
        reason="group",
        **{"return": "T-ETH-R2"},
    )


class SpecialistTests(unittest.TestCase):
    def test_saved_generation_is_checked_independently(self):
        folder = ROOT / "itinerary"
        for task in ("proposal", "revision", "retime"):
            with self.subTest(task=task):
                request = read(folder / f"{task}_input.json")
                response = read(folder / f"{task}_output.json")
                self.assertEqual(response["request_id"], request["request_id"])
                self.assertEqual(response["plan_version"], request["plan_version"])
                self.assertFalse(any("error_type" in f for f in response["findings"]))
                plan = response["proposal"]
                if response["status"] == "rejected":
                    self.assertIsNone(plan)
                    plan = response["findings"][0]["results"]["rejected_candidate"]
                    self.assertTrue(response["violations"])
                else:
                    self.assertEqual(response["status"], "approved")
                    self.assertNotIn("_computed", plan)
                    c = Check(request["scenario_id"], request["destination"])
                    audit = validate(c.scenario, deepcopy(plan))
                    self.assertFalse(audit["failures"])
                request.update(task="review", plan=plan)
                audit = ItineraryAgent().run(AgentRequest(**request), tools_only=True)
                self.assertEqual(audit.violations, response["violations"])

    def test_revision_request(self):
        q = AgentRequest(**read(ROOT / "itinerary" / "revision_input.json"))
        q.check("itinerary")
        self.assertEqual(q.task, "revise")
        c = Check(q.scenario_id, q.destination)
        c.schedule(q.plan)
        self.assertEqual(c.issues, q.feedback)

    @patch("specialists.ask")
    def test_time_revision_preserves_bookings(self, ask):
        q = AgentRequest(**read(ROOT / "itinerary" / "retime_input.json"))
        before = deepcopy(q.plan)
        ask.return_value = ({"A-ETH-04": 3, "A-ETH-07": 1}, "mock")
        response = ItineraryAgent().run(q)
        self.assertEqual(response.status, "approved", response)
        self.assertEqual(before, q.plan)
        for k in ("transport", "lodging", "budget", "documents", "traveler_ids"):
            self.assertEqual(response.proposal[k], before[k])
        ask.return_value = ({"A-ETH-04": -1, "A-ETH-07": 1}, "mock")
        self.assertEqual(ItineraryAgent().run(q).status, "rejected")

    def test_wrong_city_and_invalid_time(self):
        self.item()["activity_id"] = "A-ATH-01"
        self.assertIn("grounding", self.review())
        self.item().update(activity_id="A-ETH-01", start="2027-03-12T09:00")
        result = ItineraryAgent().run(self.request("itinerary"), tools_only=True)
        self.assertEqual(result.violations[0]["constraint_type"], "structure")

    def test_non_finite_price(self):
        self.p["budget"]["total"] = float("nan")
        result = AGENTS["budget"]().run(self.request("budget"), tools_only=True)
        self.assertEqual(result.status, "rejected")

    def test_extra_cost_under_another_person(self):
        self.p["budget"]["per_traveler"] = self.c.costs(self.p)["per_traveler"]
        self.p["budget"]["per_traveler"]["ran"] += 100
        self.assertEqual(self.budget(), {"cost"})
        self.assertEqual(self.c.issues[0]["traveler_ids"], ["ran"])

    def test_review_reports_match_saved_evidence(self):
        for name, cls in AGENTS.items():
            with self.subTest(agent=name):
                q = AgentRequest(**read(ROOT / name / "test_input.json"))
                saved = read(ROOT / name / "test_output.json")
                response = cls().run(q, tools_only=True)
                self.assertEqual(response.status, saved["status"])
                self.assertEqual(response.violations, saved["violations"])
                self.assertEqual(response.findings[0], saved["findings"][0])
                self.assertEqual(response.request_id, q.request_id)
                self.assertIsNone(response.proposal)

    def test_invalid_requests(self):
        for change in [
            {"relaxes": ["budget"]},
            {"agent": "documents"},
            {"round": 4},
            {"plan_version": 0},
            {"request_id": ""},
        ]:
            with self.subTest(change=change):
                q = self.request("budget")
                for k, v in change.items():
                    setattr(q, k, v)
                self.assertEqual(
                    AGENTS["budget"]().run(q, tools_only=True).status, "needs_revision"
                )

    def test_preliminary_is_scoped(self):
        for name in ("documents", "budget", "accessibility"):
            with self.subTest(name=name):
                q = AgentRequest(
                    name, "early", "s1", "ETH-a", 0, 1, "analyze", ["scenario"], "ETH"
                )
                r = AGENTS[name]().run(q, tools_only=True)
                self.assertEqual(r.findings[0]["task"], "analyze")
                self.assertEqual(r.status, "approved")
                self.assertEqual(r.plan_version, 0)
                self.assertIsNone(r.proposal)

    def test_document_allocations(self):
        self.london()
        self.p["documents"] = [
            {"doc_id": "DOC-UK-ETA", "traveler_ids": list(self.c.people)}
        ]
        self.c.documents(self.p)
        self.assertEqual(self.c.issues, [])
        self.p["documents"] *= 2
        self.c.document_coverage(self.p)
        self.assertEqual(len(self.c.issues), 5)

    def test_extra_document(self):
        self.p["documents"] = [{"doc_id": "DOC-UK-ETA", "traveler_ids": ["itai"]}]
        self.assertIn("documents", self.review("documents"))

    def test_saturday_service_on_correct_date(self):
        c = self.c
        c.days[0] = "2027-03-13"
        c.routes["outbound"] = []
        self.p["transport"][0]["date"] = c.days[0]
        c.documents(self.p)
        self.assertTrue(any(v["constraint_type"] == "service" for v in c.issues))

    def test_bus_and_flight_buffers(self):
        self.assertEqual(self.c.window(self.c.catalog["T-ETH-B2"]), 8 * 60)
        self.assertEqual(self.c.window(self.c.catalog["T-ETH-R1"]), 9 * 60)
        self.assertEqual(self.c.window(self.c.catalog["T-ETH-F1"]), 8 * 60 + 55)

    def test_exact_costs_match_validator(self):
        p = deepcopy(self.p)
        validate(self.c.scenario, p)
        self.assertEqual(self.c.costs(self.p), p["_computed"])

    def test_cheap_tickets_recommended(self):
        self.c.scenario["group_budget_ils"] = 10000
        self.budget()
        self.assertTrue(any("T-ETH-B1" in s for s in self.c.facts["savings"]))

    @patch("specialists.llm_client.chat", return_value=("mock", '{"priority":0}'))
    def test_distinct_prompts(self, chat):
        for name, cls in AGENTS.items():
            r = cls().run(self.request(name))
            self.assertEqual(r.status, "approved")
            self.assertIn(name, chat.call_args.args[3][0]["content"])
            self.assertIn(
                "priority", chat.call_args.kwargs["ollama_format"]["properties"]
            )

    @patch("specialists.llm_client.chat", return_value=("mock", "invalid json"))
    def test_bad_json_is_technical(self, chat):
        result = AGENTS["accessibility"]().run(self.request("accessibility"))
        self.assertEqual(result.status, "needs_revision")
        self.assertEqual(result.findings[-1]["error_type"], "model")

    def setUp(self):
        self.c = Check("s2", "ETH")
        self.p = ItineraryAgent().build(self.c, selection())

    def request(self, name):
        return AgentRequest(
            name, "test", "s2", "ETH-a", 1, 1, "review", ["plan"], "ETH", plan=self.p
        )

    def review(self, name="itinerary"):
        out = AGENTS[name]().run(self.request(name), tools_only=True)
        self.assertFalse(any("error_type" in f for f in out.findings), out.findings)
        return {v["constraint_type"] for v in out.violations}

    def budget(self):
        self.c.budget(self.p)
        return {v["constraint_type"] for v in self.c.issues}

    def test_valid_and_shared(self):
        self.assertFalse(self.budget())
        self.assertEqual(self.c.facts["per_traveler"]["ran"], 560 + 450 * 4)
        self.assertEqual(self.c.facts["per_traveler"]["yael"], 560 + 600 * 4)
        self.assertEqual(self.c.facts["by_category"]["activities"], 180)
        self.assertEqual(self.c.facts["total"], 12580)
        self.assertEqual(self.c.facts["personal_remaining"]["ran"], 840)

    def test_group(self):
        self.c.scenario["group_budget_ils"] = 10000
        self.assertEqual(self.budget(), {"group_budget"})

    def test_individual(self):
        self.c.people["ran"]["personal_budget_ils"] = 2000
        self.assertEqual(self.budget(), {"personal_budget"})

    def test_combined(self):
        self.c.scenario["group_budget_ils"] = 10000
        self.c.people["ran"]["personal_budget_ils"] = 2000
        self.p["budget"]["total"] = 10
        self.assertEqual(self.budget(), {"personal_budget", "group_budget", "cost"})

    def test_room_cost(self):
        self.p["budget"]["by_category"]["lodging"] *= 2
        self.assertIn("cost", self.budget())

    def test_activity_participant(self):
        self.p["days"][1]["items"][0]["traveler_ids"].append("ran")
        self.assertIn("cost", self.budget())
        self.assertEqual(self.c.facts["per_traveler"]["ran"], 2405)

    def london(self):
        self.c = Check("s2", "LON")
        self.p["destination"] = "LON"
        self.p["transport"][0]["transport_id"] = "T-LON-F1"
        self.p["transport"][1]["transport_id"] = "T-LON-R1"
        self.p["lodging"][0]["hotel_id"] = "H-LON-3"
        for d in self.p["days"]:
            d["items"] = []
        self.p["budget"] = self.c.costs(self.p)

    def test_missing_eta_and_local(self):
        self.london()
        b = self.p["budget"]["by_category"]
        del b["documents"], b["local_transport"]
        self.assertTrue({"documents", "cost"} <= self.budget())
        self.assertEqual(self.c.facts["by_category"]["documents"], 375)
        self.assertEqual(self.c.facts["by_category"]["local_transport"], 1750)

    def test_lower_bound(self):
        c = Check("s4", "LON")
        c.minimum()
        self.assertEqual(c.facts["lower_bound"], 21305)
        self.assertEqual(c.issues[0]["constraint_type"], "minimum")

    def test_domestic(self):
        self.c.people["ran"]["passport_expires"] = "2020-01-01"
        self.c.documents(self.p)
        self.assertFalse(self.c.issues)

    def test_calendar_passport(self):
        for expiry, invalid in [("2027-06-11", False), ("2027-06-10", True)]:
            with self.subTest(expiry=expiry):
                c = Check("s4", "ATH")
                c.people["yael"]["passport_expires"] = expiry
                c.documents()
                self.assertEqual(c.facts["required_expiry"], "2027-06-11")
                self.assertEqual(bool(c.issues), invalid)

    def test_london_expiry(self):
        self.london()
        self.c.people["ran"]["passport_expires"] = "2027-03-14"
        self.c.documents(self.p)
        self.assertEqual(self.c.facts["required_expiry"], "2027-03-15")
        self.assertTrue(
            {"passport", "documents"} <= {x["constraint_type"] for x in self.c.issues}
        )

    def test_single_missing_document(self):
        self.london()
        self.p["documents"] = [
            {"doc_id": "DOC-UK-ETA", "traveler_ids": list(self.c.people)[:-1]}
        ]
        self.c.document_coverage(self.p)
        self.assertEqual([v["traveler_ids"] for v in self.c.issues], [["yael"]])

    def test_domestic_forbidden(self):
        c = Check("s4", "ETH")
        c.documents()
        self.assertEqual(c.issues[0]["constraint_type"], "destination")

    def test_exclusion_and_saturday(self):
        self.p["traveler_ids"].remove("yael")
        self.p["transport"][0]["date"] = "2027-03-13"
        self.assertTrue({"everyone_travels", "service"} <= self.review("documents"))

    def test_eligible(self):
        self.assertFalse(self.review("accessibility"))
        self.c.access()
        self.assertNotIn("H-ETH-3", self.c.facts["eligible"]["dana"])
        self.assertIn("A-ETH-03", self.c.facts["eligible"]["ran"])

    def test_boundary_and_subgroup(self):
        self.c.people["noa"]["max_steps"] = 7
        self.c.people["dana"]["max_steps"] = 8
        self.c.access(self.p)
        self.assertEqual([x["traveler_ids"] for x in self.c.issues], [["noa"]])
        self.item().update(activity_id="A-ETH-03", traveler_ids=["ran"])
        self.assertFalse(self.review("accessibility"))

    def test_inaccessible_both(self):
        self.p["lodging"][0]["hotel_id"] = "H-ETH-3"
        self.item()["activity_id"] = "A-ETH-03"
        self.c.access(self.p)
        self.assertEqual(len(self.c.issues), 2)
        self.assertIn("H-ETH-1", self.c.issues[0]["evidence"][0]["alternatives"])

    def item(self):
        return self.p["days"][1]["items"][0]

    def test_valid_trip(self):
        self.assertFalse(self.review())
        self.assertFalse(validate(self.c.scenario, deepcopy(self.p))["failures"])

    def test_unknown_ids(self):
        for obj, key in [
            (self.item(), "activity_id"),
            (self.p["transport"][0], "transport_id"),
            (self.p["lodging"][0], "hotel_id"),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: "fake"}):
                self.assertIn("grounding", self.review())

    def test_closed_saturday(self):
        self.p["days"][2]["items"][0].update(
            activity_id="A-ETH-02", start="08:00", end="13:00"
        )
        self.assertIn("hours", self.review())

    def test_friday_override(self):
        self.item().update(activity_id="A-ETH-05", start="14:00", end="15:30")
        self.assertIn("hours", self.review())

    def test_hours_duration(self):
        self.item().update(start="08:00", end="09:00")
        self.assertTrue({"duration", "hours"} <= self.review())

    def test_overlap_and_disjoint(self):
        other = dict(self.item(), traveler_ids=["ran"])
        self.p["days"][1]["items"].append(other)
        self.assertNotIn("overlap", self.review())
        other["traveler_ids"].append("noa")
        self.assertIn("overlap", self.review())

    def test_vegetarian(self):
        self.item().update(
            activity_id="A-ETH-05", start="12:00", end="13:30", traveler_ids=["itai"]
        )
        self.assertIn("dietary", self.review())

    def test_rooms(self):
        h = self.p["lodging"][0]
        h["rooms"][0]["room_type"] = "single"
        h["check_out"] = "2027-03-14"
        self.assertTrue({"occupancy", "beds"} <= self.review())

    def test_arrival_and_departure(self):
        for n, start, end in [(0, "08:30", "11:30"), (-1, "14:00", "17:00")]:
            with self.subTest(day=n):
                self.p["days"][n]["items"] = [dict(self.item(), start=start, end=end)]
                self.assertIn("timing", self.review())
                self.p["days"][n]["items"] = []

    def test_missing_day(self):
        self.p["days"].pop()
        self.assertIn("days", self.review())

    def test_tradeoff(self):
        self.p["days"][2]["items"].clear()
        self.assertIn("tradeoff", self.review())
        self.p["tradeoffs"] = [
            {
                "traveler_id": "itai",
                "issue": "חיי לילה",
                "decision": "ויתרנו על הבילוי",
                "reason": "חיסכון של 90 ש״ח",
            }
        ]
        self.assertNotIn("tradeoff", self.review())

    @patch("specialists.ask")
    def test_propose_revise(self, ask):
        ask.return_value = (selection(), "mock")
        q = self.request("itinerary")
        q.task = "propose"
        q.plan = None
        self.assertEqual(ItineraryAgent().run(q).proposal, self.p)
        self.item()["end"] = "10:00"
        q.task, q.plan_version, q.round, q.plan = "revise", 2, 2, self.p
        q.feedback = (
            ItineraryAgent().run(self.request("itinerary"), tools_only=True).violations
        )
        result = ItineraryAgent().run(q)
        self.assertEqual(result.status, "approved", result)
        self.assertTrue(ask.call_args.args[1]["feedback"])
        self.assertEqual(result.proposal["days"][1]["items"][0]["end"], "12:00")

    @patch("specialists.ask", side_effect=TimeoutError("offline"))
    def test_failure(self, ask):
        q = self.request("budget")
        self.assertEqual(AGENTS["budget"]().run(q).status, "needs_revision")
        self.p["budget"]["total"] = 1
        self.assertEqual(AGENTS["budget"]().run(q).status, "rejected")

    @patch(
        "specialists.ask", return_value=({"status": "approved", "priority": 0}, "mock")
    )
    def test_cannot_override(self, ask):
        self.p["budget"]["total"] = 0
        self.assertEqual(
            AGENTS["budget"]().run(self.request("budget")).status, "rejected"
        )

    def test_guardrails(self):
        for obj, update in [
            (self.item(), {"open": "00:00"}),
            (self.item(), {"price_pp": 0}),
            (self.item(), {"traveler_ids": ["fake"]}),
            (self.p, {"_relax": ["budget"]}),
            (self.p["days"][0], {"date": "2027-02-30"}),
        ]:
            with self.subTest(update=update), patch.dict(obj, update):
                self.assertEqual(
                    ItineraryAgent()
                    .run(self.request("itinerary"), tools_only=True)
                    .status,
                    "rejected",
                )
