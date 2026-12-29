"""Offline LangGraph tests. No official files or model calls."""

import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import travel_graph as g
from candidate_search import assumptions, proof


def model(index=0):
    return Mock(choose=Mock(return_value=index))


class WorkflowTests(unittest.TestCase):
    def test_all(self):
        for sid in ("s1", "s2", "s3", "s4"):
            with self.subTest(sid=sid):
                m = model()
                s = g.TravelAgent(m).run(sid)
                self.assertEqual(
                    s["status"],
                    "infeasible" if sid == "s4" else "feasible",
                    s["errors"],
                )
                self.assertEqual(s["turn"], 1)
                self.assertEqual(
                    set(s["analyses"]),
                    set(s["data"]["scenario"]["destinations_allowed"]),
                )
                self.assertEqual(
                    {c.args[0] for c in m.choose.call_args_list},
                    set(g.AGENTS) | {"travel_agent"},
                )
                self.assertEqual(
                    [e["step"] for e in s["trace"]], list(range(1, len(s["trace"]) + 1))
                )
                self.assertFalse(
                    g.official["check_trace"](
                        s["trace"], s["data"]["scenario"], s["status"]
                    )[0]
                )
                for city in s["targets"]:
                    self.assertEqual(s["approvals"][city], dict.fromkeys(g.AGENTS, 1))
                self.assertEqual(
                    len({x["request"]["request_id"] for x in s["responses"]}),
                    len(s["responses"]),
                )

    def test_preliminary(self):
        s = {"sid": "s4"}
        a = g.TravelAgent(model())
        a.initialize(s)
        self.assertEqual((s["version"], s["turn"], s["status"]), (0, 1, "running"))
        a.analyze(s)
        self.assertEqual(
            {k: v[0]["constraint_type"] for k, v in s["evidence"].items()},
            {"ETH": "destination", "ATH": "passport", "LON": "minimum"},
        )
        self.assertEqual(s["analyses"]["LON"]["budget"]["lower_bound"], 21305)
        self.assertTrue(s["conditional"])

    def test_alternatives(self):
        s = g.TravelAgent(model()).run("s4")
        result = s["result"]
        self.assertNotIn("destination", result)
        self.assertEqual(result["question_for_human"].count("?"), 1)
        self.assertEqual(len(result["violated_constraints"]), 3)
        self.assertEqual(s["trace"][-1]["action"], "escalate")
        self.assertEqual(len(result["alternatives"]), 2)
        for alt in result["alternatives"]:
            self.assertIn(alt["relaxes"], [["abroad_only"], ["passport"], ["budget"]])
            self.assertEqual(
                sum(alt["budget"]["per_traveler"].values()), alt["budget"]["total"]
            )
            c = assumptions("s4", alt["destination"], alt["relaxes"])
            c.schedule(alt)
            c.documents(alt)
            c.budget(alt)
            self.assertFalse(c.issues)
        self.assertTrue(proof(g.Check("s4", "ATH")))

    def test_budget_relaxation(self):
        m = model()
        m.choose.side_effect = lambda name, context, options: next(
            (
                i
                for i, x in enumerate(options)
                if name == "travel_agent" and x["city"] == "LON"
            ),
            0,
        )
        s = g.TravelAgent(m).run("s4")
        self.assertEqual(s["status"], "infeasible", s["errors"])
        item = s["result"]["alternatives"][0]
        self.assertEqual(item["relaxes"], ["budget"])
        self.assertIn(str(item["budget"]["total"] - 17000), item["condition"])

    def test_illegal_relaxations(self):
        for relax in [["max_steps"], ["budget"], ["passport", "abroad_only"]]:
            with self.assertRaises(ValueError):
                assumptions("s4", "ETH", relax)
        self.assertTrue(proof(assumptions("s4", "ETH")))

    def test_improper_final_approval(self):
        s = g.TravelAgent(model()).run("s1")
        city = s["targets"][0]
        p = s["proposals"][city]
        for change in ("stale", "veto", "tampering", "traveler", "day", "cost"):
            t = deepcopy(s)
            candidate = deepcopy(p)
            if change == "stale":
                t["approvals"][city]["budget"] = 0
            if change == "veto":
                t["vetoes"] = [{"reason": "blocked"}]
            if change == "tampering":
                candidate["_relax"] = ["budget"]
            if change == "traveler":
                candidate["traveler_ids"].pop()
            if change == "day":
                candidate["days"].pop()
            if change == "cost":
                candidate["budget"]["total"] = 0
            with self.subTest(change=change), self.assertRaises(ValueError):
                g.audit(t, city, candidate, [])

    def inject(self, names, always=False, switch=False):
        original = g.review_domain

        def veto(name, q, conditions):
            r = original(name, q, conditions)
            if q.task == "review" and name in names and (always or q.plan_version == 1):
                r.status = "rejected"
                r.violations = [
                    dict(
                        constraint_type=name,
                        traveler_ids=[],
                        affected_item_ids=[],
                        evidence=[{"test": True}],
                        reason="mock veto",
                        suggested_resolution="revise",
                    )
                ]
            return r

        def choose(name, context, options):
            if switch and name == "travel_agent" and context["round"] > 1:
                return next(i for i, row in enumerate(options) if row["city"] == "LON")
            return 0

        with patch.object(g, "review_domain", side_effect=veto):
            m = model()
            m.choose.side_effect = choose
            return g.TravelAgent(m).run("s1")

    def test_revision(self):
        for names in (
            ["budget"],
            ["accessibility"],
            ["documents"],
            ["documents", "budget", "accessibility"],
        ):
            with self.subTest(names=names):
                s = self.inject(names)
                self.assertEqual(s["status"], "feasible", s["errors"])
                self.assertEqual(s["turn"], 2)
                self.assertEqual(len(s["feedback"]), len(names))
                self.assertNotEqual(*s["history"])
                self.assertEqual(set(s["approvals"]["ETH"].values()), {2})
                self.assertTrue(any(t["action"] == "revise" for t in s["trace"]))

    def test_switch_and_soft_compromise(self):
        s = self.inject(["budget"], switch=True)
        self.assertEqual(s["targets"], ["LON"])
        self.assertEqual(s["turn"], 2)
        self.assertNotIn("ETH", s["approvals"])
        self.assertTrue(all(t["reason"] for t in s["result"]["tradeoffs"]))
        self.assertTrue(s["result"]["tradeoffs"])
        self.assertIn("H-LON-2", s["result"]["tradeoffs"][0]["reason"])

    def test_round_cap_is_not_impossibility(self):
        s = self.inject(list(g.AGENTS), always=True)
        self.assertEqual(s["status"], "unresolved")
        self.assertEqual(s["turn"], 3)
        self.assertEqual(len(s["history"]), 3)
        self.assertFalse(s["result"])
        self.assertFalse(s["conditional"])

    @patch.object(g, "menu", return_value=[])
    def test_incomplete_search(self, _):
        for sid in ("s1", "s4"):
            s = g.TravelAgent(model()).run(sid)
            self.assertEqual(s["status"], "unresolved")
            self.assertFalse(s["result"])

    def test_stale_agent(self):
        original = g.review_domain

        def stale(*args):
            r = original(*args)
            r.plan_version += 1
            return r

        with patch.object(g, "review_domain", side_effect=stale):
            self.assertError(g.TravelAgent(model()).run("s2"))

    def assertError(self, state):
        self.assertEqual(state["status"], "technical_error")
        self.assertTrue(state["errors"])
        self.assertFalse(state["result"])

    def test_fail_closed(self):
        for target in (
            "travel_graph.StateGraph.compile",
            "travel_graph.review_domain",
            "travel_graph.menu",
            "travel_graph.ItineraryAgent.build",
            "travel_graph.jsonschema.validate",
            "travel_graph.Model.choose",
        ):
            with (
                self.subTest(target=target),
                patch(target, side_effect=RuntimeError("test")),
            ):
                engine = (
                    g.Model(".") if target == "travel_graph.Model.choose" else model()
                )
                self.assertError(g.TravelAgent(engine).run("s1"))

    def test_provider_errors(self):
        for answer in (
            ConnectionError("offline"),
            ("mock", "invalid"),
            ("mock", '{"choice":-1}'),
            ("mock", '{"choice":true}'),
            ("mock", '{"status":"approved"}'),
        ):
            with (
                TemporaryDirectory() as temp,
                patch.object(g.llm_client, "chat", side_effect=[answer]) as chat,
            ):
                self.assertError(g.TravelAgent(g.Model(temp)).run("s2"))
                self.assertEqual(chat.call_count, 1)

    def test_conflicting_priorities(self):
        m = model()
        m.choose.side_effect = lambda name, context, options: (
            len(options) - 1 if name == "budget" else 0
        )
        s = g.TravelAgent(m).run("s1")
        self.assertNotEqual(
            s["recommendations"]["budget"], s["recommendations"]["documents"]
        )
        self.assertEqual(s["status"], "feasible")
        self.assertFalse(s["vetoes"])
