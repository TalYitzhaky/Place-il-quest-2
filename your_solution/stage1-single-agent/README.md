# Stage 1 single-agent baseline

## Recorded results

All five completed runs used Ollama with `qwen2.5:7b`. The [Hebrew failure log](failure-log.md) groups repeated errors and includes manual checks.

| Scenario | Model verdict | Reported errors | Main findings |
|---|---|---|---|
| [S1](runs/20261223T165401496692Z-s1/validation.json) | feasible | 16 | Early start, short activities, triple booking, dietary violation, incorrect total and incomplete tradeoff. Manual review also found an unnecessary ETA and a missing day. |
| [S2 first run](runs/20261223T153115182705Z-s2/validation.json) | feasible | 20 | Duplicate and missing tickets, room capacity, Saturday closure, invalid times and partial cost calculation |
| [S2 second run](runs/20261223T154727632186Z-s2/validation.json) | infeasible | 8 | Unsupported exclusion of Yael, budget overruns, inaccessible lodging, closing time and incomplete tradeoffs |
| [S3](runs/20261223T145234746582Z-s3/validation.json) | feasible | 26 | Arrival times, durations, accessibility, costs and incomplete tradeoff |
| [S4](runs/20261223T184101795764Z-s4/validation.json) | infeasible | 16 | Correct verdict, but both alternatives lack complete plans. The model proposed relaxing Dana’s step limit and missed Yael’s passport restriction. |

Follow the [setup instructions](../yourProjectCode/README.md). Each invocation sends one request using the system block from [prompt.md](prompt.md) and the complete scenario, four data files and schema. No validator output goes back to the model.

Each UTC-stamped directory under runs contains messages.json, run.json and validation.json. A successful HTTP response adds response.json with the provider payload. raw.txt preserves the assistant content and plan.json stores the parsed JSON when possible. Connection failures leave actual_model null and validation skipped.

The CLI calls the supplied check_trip_plan directly without a Stage 4 trace. It also flags missing plan fields, incomplete tradeoffs and explicit relaxations in a feasible plan. These checks cover only part of the schema. Review every day and each wish against the input, verify the stated reasons and independently check whether any allowed destination satisfies all hard constraints before accepting infeasibility.

For S2 and S3 retain every attempt. If fewer than three genuine failures emerge, repeat independent runs with the same prompt. Record findings in [failure-log.md](failure-log.md) using verbatim raw.txt excerpts. Offline tests use temporary folders and never count as experiments.
