"""Turn every run in loadtest/results/ into report charts and a summary table.

For each run folder (written by run-steps.ps1: meta.json plus rooms-NNN_stats.csv per step) it
reads p50/p95/p99, request rate and failures for the measured requests, then writes:
  results/p95_votes.png       p95 of POST /api/input/votes against simulated players, one line per run
  results/p95_answers.png     the same for POST /api/input/answers
  results/p95_e2e.png         end-to-end pipeline latency (voting closed -> result, grace removed)
  results/throughput.png      votes per second handled against simulated players
  results/summary.md          one table per run, ready to paste into the report

Usage: .venv\\Scripts\\python loadtest\\analyze.py [--results loadtest/results] [--runs A-1-replica B-2-replicas ...]
"""

import argparse
import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

VOTES = "POST /api/input/votes"
ANSWERS = "POST /api/input/answers"
E2E = "WS e2e: voting closed -> result"
WS = "WS connect"
TRACKED = [VOTES, ANSWERS, E2E, WS]


def num(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_run(folder: Path) -> dict | None:
    meta_file = folder / "meta.json"
    if not meta_file.exists():
        return None
    meta = json.loads(meta_file.read_text(encoding="utf-8-sig"))
    steps = []
    for step in meta["steps"]:
        stats_file = folder / f"rooms-{step['rooms']:03d}_stats.csv"
        if not stats_file.exists():
            continue
        rows = {}
        with stats_file.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                rows[row["Name"]] = row
        entry = {"rooms": step["rooms"], "players": step["players"], "metrics": {}}
        for name in TRACKED + ["Aggregated"]:
            row = rows.get(name)
            if row:
                entry["metrics"][name] = {
                    "count": int(row["Request Count"]), "failures": int(row["Failure Count"]),
                    "rps": num(row["Requests/s"]), "p50": num(row["50%"]), "p95": num(row["95%"]),
                    "p99": num(row["99%"]), "max": num(row["Max Response Time"]),
                }
        # requests that lost a race (already voted / voting closed) are counted separately
        entry["late"] = sum(int(r["Request Count"]) for n, r in rows.items() if n.endswith("(409)") or n.endswith("(410)"))
        steps.append(entry)
    return {"name": meta["run"], "meta": meta, "steps": steps} if steps else None


def chart(runs: list[dict], metric: str, field: str, title: str, ylabel: str, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(8, 4.5))
    top = 0.0
    for run in runs:
        pts = [(s["players"], s["metrics"][metric][field]) for s in run["steps"]
               if metric in s["metrics"] and s["metrics"][metric][field] is not None]
        if pts:
            xs, ys = zip(*pts)
            ax.plot(xs, ys, marker="o", linewidth=2, label=run["name"])
            top = max(top, *ys)
    if not top:
        plt.close(fig)
        return
    ax.set_title(title)
    ax.set_xlabel("Simulated players")
    ax.set_ylabel(ylabel)
    ax.grid(True, alpha=0.3)
    ax.set_ylim(0, top * 1.2)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"wrote {path}")


def fmt(v, digits=0):
    return "-" if v is None else f"{v:.{digits}f}"


def summary(runs: list[dict], path: Path) -> None:
    lines = ["# Load test results", ""]
    for run in runs:
        m = run["meta"]
        lines += [f"## {run['name']}", "",
                  f"Target `{m['target']}`, {m['players_per_room']} players per room"
                  + (f" + {m['audience']} audience" if m.get("audience") else "")
                  + f", {m['step_seconds']} s per step.", "",
                  "| Players | Votes/s | Vote p50 | Vote p95 | Vote p99 | Answer p95 | E2E p50 | E2E p95 | Failures | Late (409/410) |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for s in run["steps"]:
            v = s["metrics"].get(VOTES, {})
            a = s["metrics"].get(ANSWERS, {})
            e = s["metrics"].get(E2E, {})
            agg = s["metrics"].get("Aggregated", {})
            lines.append(f"| {s['players']} | {fmt(v.get('rps'), 1)} | {fmt(v.get('p50'))} | {fmt(v.get('p95'))} | "
                         f"{fmt(v.get('p99'))} | {fmt(a.get('p95'))} | {fmt(e.get('p50'))} | {fmt(e.get('p95'))} | "
                         f"{agg.get('failures', 0)} | {s['late']} |")
        lines += ["", "Latencies in ms. E2E = voting closed -> result on the player's socket, minus the fixed 1 s grace.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", default=str(Path(__file__).parent / "results"))
    parser.add_argument("--runs", nargs="*", help="Run folder names to include (default: all)")
    args = parser.parse_args()
    results = Path(args.results)
    folders = sorted(p for p in results.iterdir() if p.is_dir()) if results.exists() else []
    if args.runs:
        folders = [results / r for r in args.runs]
    runs = [r for r in (load_run(f) for f in folders) if r]
    if not runs:
        raise SystemExit(f"No runs found in {results} (each needs meta.json and rooms-NNN_stats.csv)")

    chart(runs, VOTES, "p95", "POST /api/input/votes: p95 latency", "p95 latency (ms)", results / "p95_votes.png")
    chart(runs, ANSWERS, "p95", "POST /api/input/answers: p95 latency", "p95 latency (ms)", results / "p95_answers.png")
    chart(runs, E2E, "p95", "End to end: voting closed -> result (1 s grace removed)", "p95 latency (ms)",
          results / "p95_e2e.png")
    chart(runs, VOTES, "rps", "Votes handled per second", "votes / s", results / "throughput.png")
    summary(runs, results / "summary.md")


if __name__ == "__main__":
    main()
