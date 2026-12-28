"""Search quality eval: asks every question in eval/questions.json (Chinese and
English) through the real agent and scores the photos that come back.

Usage: uv run python -m app.evaluate            # writes eval/results.md
       uv run python -m app.evaluate --only dog

Per question: precision (of what came back, how much was right), recall (of
what should come back, how much did), F1, whether the route was one we accept,
and latency. Photos marked "acceptable" count neither way; the edited copies in
photos/cleanup-demo are ignored so cleanup demos do not move the scores.

Calls Claude about twice per question: roughly one US cent for the whole set.
"""

import argparse
import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from app import services
from app.db import connect

EVAL_DIR = Path(__file__).resolve().parent.parent / "eval"
IGNORED_FOLDERS = ("cleanup-demo/",)


@dataclass
class Score:
    case: str
    lang: str
    question: str
    route: str
    route_ok: bool
    precision: float
    recall: float
    seconds: float
    missed: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)

    @property
    def f1(self) -> float:
        total = self.precision + self.recall
        return 2 * self.precision * self.recall / total if total else 0.0


def photo_key(file_path: str) -> str | None:
    """'.../photos/commons-samples/38_taiwan.jpg' -> '38_taiwan'; None if ignored."""
    if any(folder in file_path for folder in IGNORED_FOLDERS):
        return None
    return Path(file_path).stem


def score(case: dict, lang: str, keys: list[str], route: str, seconds: float) -> Score:
    expected, acceptable = set(case["expected"]), set(case.get("acceptable", []))
    found = {k for k in keys if k is not None}
    right = found & expected
    counted = found - acceptable
    precision = len(right) / len(counted) if counted else (1.0 if not expected else 0.0)
    recall = len(right) / len(expected) if expected else 1.0
    return Score(
        case=case["id"], lang=lang, question=case[lang], route=route,
        route_ok=route in case["routes"], precision=precision, recall=recall, seconds=seconds,
        missed=sorted(expected - found), wrong=sorted(counted - expected),
    )


def ask(conn, client, question: str, history: list[dict]) -> tuple[list[str], str, dict, float]:
    start = time.perf_counter()
    response = services.chat(conn, client, question, history)
    keys = [photo_key(p.file_path) for p in response.photos]
    return keys, response.route, response.plan, time.perf_counter() - start


def run_case(conn, client, case: dict, lang: str) -> Score:
    history = []
    if "history" in case:
        earlier = case["history"][lang]
        _, _, plan, _ = ask(conn, client, earlier, [])
        history = [{"question": earlier, "plan": plan}]
    keys, route, _, seconds = ask(conn, client, case[lang], history)
    return score(case, lang, keys, route, seconds)


def report(scores: list[Score]) -> str:
    def mean(values):
        return statistics.mean(values) if values else 0.0

    lines = ["# Memora search eval", ""]
    lines.append("| | precision | recall | F1 | route OK | median latency |")
    lines.append("|---|---|---|---|---|---|")
    for label, group in (("中文", [s for s in scores if s.lang == "zh"]),
                         ("English", [s for s in scores if s.lang == "en"]),
                         ("**All**", scores)):
        lines.append(
            f"| {label} | {mean([s.precision for s in group]):.2f} | {mean([s.recall for s in group]):.2f} "
            f"| {mean([s.f1 for s in group]):.2f} | {sum(s.route_ok for s in group)}/{len(group)} "
            f"| {statistics.median([s.seconds for s in group]) if group else 0:.1f}s |"
        )
    lines += ["", "| case | lang | question | route | P | R | missed | wrong |", "|---|---|---|---|---|---|---|---|"]
    for s in scores:
        route = s.route if s.route_ok else f"**{s.route}** ✗"
        lines.append(
            f"| {s.case} | {s.lang} | {s.question} | {route} | {s.precision:.2f} | {s.recall:.2f} "
            f"| {', '.join(s.missed) or '—'} | {', '.join(s.wrong) or '—'} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Score search quality on the eval question set.")
    parser.add_argument("--only", help="run just this case id")
    parser.add_argument("--out", type=Path, default=EVAL_DIR / "results.md")
    args = parser.parse_args()
    cases = json.loads((EVAL_DIR / "questions.json").read_text())["cases"]
    if args.only:
        cases = [c for c in cases if c["id"] == args.only]
    client = anthropic.Anthropic()
    scores = []
    with connect() as conn:
        for case in cases:
            for lang in ("zh", "en"):
                s = run_case(conn, client, case, lang)
                scores.append(s)
                print(f"{s.case:18} {lang}  P={s.precision:.2f} R={s.recall:.2f} route={s.route}{'' if s.route_ok else ' ✗'}  {s.seconds:.1f}s")
    text = report(scores)
    args.out.write_text(text)
    print(f"\nWrote {args.out}")


if __name__ == "__main__":
    main()
