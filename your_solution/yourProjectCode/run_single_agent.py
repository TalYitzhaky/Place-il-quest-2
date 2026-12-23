import argparse
import json
import runpy
from datetime import datetime, timezone
from pathlib import Path

import llm_client

SOLUTION = Path(__file__).resolve().parents[1]
STAGE = SOLUTION / "stage1-single-agent"
DATA = SOLUTION.parent / "instructions_and_data"
SCENARIOS = ("s1", "s2", "s3", "s4")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def load_inputs(scenario):
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    return {
        "scenario": read(DATA / "scenarios" / f"{scenario}.json"),
        **{name: read(DATA / "data" / f"{name}.json")
           for name in ("transport", "hotels", "activities", "rules")},
        "schema": read(DATA / "output-format" / "trip_plan.schema.json"),
    }


def messages(inputs):
    prompt = (STAGE / "prompt.md").read_text(encoding="utf-8")
    system = prompt.split("```text\n")[1].split("\n```")[0]
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(inputs, ensure_ascii=False, separators=(",", ":"))}]


def validate(scenario, plan):
    official = runpy.run_path(str(DATA / "selfValidationTool" / "validate.py"))
    world = official["World"](str(DATA / "data"))
    failures, warnings = official["check_trip_plan"](world, scenario, plan)
    review = ["Compare wishes and tradeoff reasons with actual bookings."]
    if plan.get("status") == "infeasible":
        review.append("Verify infeasibility independently across all allowed destinations.")
        plans = plan.get("alternatives", [])
    else:
        plans = [plan]
        if plan.get("relaxes"):
            failures.append("Only alternatives may relax constraints")
    for index, item in enumerate(plans, 1):
        for field in ("destination", "transport", "lodging", "days", "documents", "budget", "tradeoffs"):
            if field not in item:
                failures.append(f"Plan {index} missing {field}")
        if any(not str(t.get(k) or "").strip() for t in item.get("tradeoffs", [])
               for k in ("traveler_id", "issue", "decision", "reason")):
            failures.append(f"Plan {index} incomplete tradeoff")
    return dict(status="failed" if failures else "checked", failures=failures,
                warnings=warnings, manual_review=review)


def execute(scenario, root=STAGE / "runs"):
    folder = root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + scenario)
    folder.mkdir(parents=True)
    meta = dict(scenario_id=scenario, execution_id=folder.name, actual_model=None, error=None)
    report = {"status": "skipped"}
    phase = "configuration"
    try:
        provider, model, key = llm_client.settings()
        meta.update(provider=provider, requested_model=model)
        phase = "input"
        inputs = load_inputs(scenario)
        request = messages(inputs)
        save(folder / "messages.json", request)
        phase = "provider"
        meta["actual_model"], content = llm_client.chat(provider, model, key, request, folder)
        phase = "parse"
        (folder / "raw.txt").write_bytes(content.encode("utf-8"))
        plan = json.loads(content)
        save(folder / "plan.json", plan)
        phase = "validation"
        report = validate(inputs["scenario"], plan)
    except Exception as exc:
        meta["error"] = f"{phase}: {type(exc).__name__}: {exc}"
        if phase == "validation":
            report = {"status": "error", "error": meta["error"]}
    save(folder / "validation.json", report)
    save(folder / "run.json", meta)
    return folder, meta["error"], report["status"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    folder, error, status = execute(parser.parse_args().scenario)
    print(folder, error or status)
    raise SystemExit(1 if error else 2 if status == "failed" else 0)
