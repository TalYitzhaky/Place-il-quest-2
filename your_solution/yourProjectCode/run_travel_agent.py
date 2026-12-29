import argparse
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from run_single_agent import SCENARIOS, SOLUTION, save
from travel_graph import STAGE, Model, TravelAgent


def execute(sid, args):
    folder = (
        STAGE
        / "diagnostics"
        / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + sid)
    )
    folder.mkdir(parents=True)
    start = monotonic()
    try:
        model = Model(folder, args.model, args.server, args.timeout)
    except (OSError, ValueError) as exc:
        save(
            folder / "state.json",
            dict(sid=sid, status="technical_error", errors=[str(exc)]),
        )
        print(sid, "Configuration error", folder)
        return False
    state = TravelAgent(model, args.verbose).run(sid)
    save(folder / "state.json", state)
    save(folder / "metrics.json", dict(seconds=monotonic() - start, calls=model.calls))
    print(sid, state["status"], state.get("errors"), folder, flush=True)
    if state["status"] not in ("feasible", "infeasible"):
        return False
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for stem, k in (("trip_plan", "result"), ("trace", "trace")):
        dest = args.output_dir / f"{stem}_{sid}.json"
        tmp = dest.with_suffix(".tmp")
        save(tmp, state[k])
        tmp.replace(dest)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--scenario", choices=SCENARIOS)
    target.add_argument("--all", action="store_true")
    parser.add_argument("--model")
    parser.add_argument("--server", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=SOLUTION / "outputs")
    args = parser.parse_args()
    results = [execute(s, args) for s in (SCENARIOS if args.all else [args.scenario])]
    raise SystemExit(0 if all(results) else 1)
