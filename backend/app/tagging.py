"""Label thousands of photos with Claude: a queue that survives interruption,
retries failures, and stays within a budget.

- Only photos and Live Photos are labelled. Screenshots are found by their
  text (app.ocr) and videos are skipped, so neither costs anything here.
- Each label is saved as soon as it arrives: Ctrl-C loses at most the photo
  in flight, and running again continues with the rest.
- A batch that was submitted but not collected is collected on the next run
  instead of being paid for twice.
- A photo that fails is retried on later runs, at most MAX_ATTEMPTS times.
- --budget stops before the next photo would go over it; every run's tokens
  and cost go into tag_usage.

Usage:
    uv run python -m app.tagging --status
    uv run python -m app.tagging --budget 5            # one request per photo
    uv run python -m app.tagging --budget 5 --batch    # Message Batches: half price, slower
    uv run python -m app.tagging --retry-failed
"""

import argparse
import time
from collections.abc import Callable
from pathlib import Path

import anthropic
import psycopg

from app import vision
from app.config import settings
from app.db import connect
from app.ingest import THUMB_DIR
from app.vision import LabelResult, Report

TAGGABLE = ("photo", "live_photo")
MAX_ATTEMPTS = 3
# Cost guess before the first reply arrives: a 1024px thumbnail plus the prompt
# is about 1,700 input tokens, and a short label with low-effort thinking stays
# well under 400 output tokens. After the first reply the run's average is used.
FIRST_GUESS_TOKENS = (1700, 400)


# --- queue state -------------------------------------------------------------


def skip_untaggable(conn: psycopg.Connection) -> None:
    conn.execute(
        "UPDATE photos SET tag_status = 'skipped' WHERE tag_status = 'pending' AND media_type <> ALL(%s)",
        (list(TAGGABLE),),
    )
    conn.commit()


def pending_ids(conn: psycopg.Connection, limit: int | None = None) -> list[int]:
    rows = conn.execute(
        "SELECT id FROM photos WHERE tag_status = 'pending' AND trashed_at IS NULL ORDER BY id LIMIT %s",
        (limit,),
    )
    return [r[0] for r in rows]


def record_failure(conn: psycopg.Connection, photo_id: int, error: str) -> None:
    conn.execute(
        "UPDATE photos SET tag_attempts = tag_attempts + 1, tag_error = %s, tag_batch_id = NULL,"
        " tag_status = CASE WHEN tag_attempts + 1 >= %s THEN 'failed' ELSE 'pending' END"
        " WHERE id = %s",
        (error[:300], MAX_ATTEMPTS, photo_id),
    )
    conn.commit()


def _apply(conn: psycopg.Connection, result: LabelResult) -> None:
    if result.label:
        vision.save_label(conn, result.photo_id, result.label)
    else:
        record_failure(conn, result.photo_id, result.error or "unknown error")


def retry_failed(conn: psycopg.Connection) -> int:
    count = conn.execute(
        "UPDATE photos SET tag_status = 'pending', tag_attempts = 0 WHERE tag_status = 'failed'"
    ).rowcount
    conn.commit()
    return count


def record_usage(conn: psycopg.Connection, report: Report) -> None:
    if not report.input_tokens and not report.output_tokens:
        return
    try:
        conn.execute(
            "INSERT INTO tag_usage (mode, model, photos, input_tokens, output_tokens, cost_usd)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            ("batch" if report.batch else "standard", settings.vision_model,
             sum(1 for r in report.results if r.label), report.input_tokens, report.output_tokens,
             round(report.cost_usd, 4)),
        )
        conn.commit()
    except psycopg.Error:
        conn.rollback()  # never lose the labels themselves over the bookkeeping


def progress(conn: psycopg.Connection) -> dict:
    counts = dict.fromkeys(("pending", "queued", "tagged", "failed", "skipped"), 0)
    for status, n in conn.execute(
        "SELECT tag_status, count(*) FROM photos WHERE trashed_at IS NULL GROUP BY tag_status"
    ):
        counts[status] = n
    spent = conn.execute("SELECT coalesce(sum(cost_usd), 0) FROM tag_usage").fetchone()[0]
    return {**counts, "spent_usd": float(spent)}


# --- cost --------------------------------------------------------------------


def next_photo_cost(report: Report) -> float:
    """Expected cost of one more photo in this run."""
    done = [r for r in report.results if r.input_tokens]
    if done:
        tokens_in = sum(r.input_tokens for r in done) / len(done)
        tokens_out = sum(r.output_tokens for r in done) / len(done)
    else:
        tokens_in, tokens_out = FIRST_GUESS_TOKENS
    return vision.cost_usd(tokens_in, tokens_out, report.batch)


# --- one request per photo -----------------------------------------------------


def run(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    limit: int | None = None,
    thumb_dir: Path = THUMB_DIR,
    budget_usd: float | None = None,
) -> Report:
    skip_untaggable(conn)
    report = Report()
    try:
        for photo_id in pending_ids(conn, limit):
            if budget_usd is not None and report.cost_usd + next_photo_cost(report) > budget_usd:
                report.stopped = f"budget of US${budget_usd:.2f} reached"
                break
            thumb = thumb_dir / f"{photo_id}.jpg"
            if not thumb.exists():
                result = LabelResult(photo_id, error="thumbnail missing")
            else:
                result = vision.label_image(client, thumb, photo_id)
            report.results.append(result)
            _apply(conn, result)
    finally:
        record_usage(conn, report)
    return report


# --- Message Batches -------------------------------------------------------------


def _collect(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    batch_id: str,
    report: Report,
    poll_seconds: float,
    sleep: Callable[[float], None],
) -> None:
    batch = client.messages.batches.retrieve(batch_id)
    while batch.processing_status != "ended":
        sleep(poll_seconds)
        batch = client.messages.batches.retrieve(batch_id)
    for item in client.messages.batches.results(batch_id):
        result = vision.batch_result(item)
        report.results.append(result)
        _apply(conn, result)
    # Anything the batch did not answer goes back in the queue.
    conn.execute(
        "UPDATE photos SET tag_status = 'pending', tag_batch_id = NULL"
        " WHERE tag_batch_id = %s AND tag_status = 'queued'",
        (batch_id,),
    )
    conn.commit()


def open_batches(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT tag_batch_id FROM photos WHERE tag_status = 'queued' AND tag_batch_id IS NOT NULL"
    )
    return [r[0] for r in rows]


def run_batch(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    limit: int | None = None,
    thumb_dir: Path = THUMB_DIR,
    budget_usd: float | None = None,
    poll_seconds: float = 30,
    sleep: Callable[[float], None] = time.sleep,
) -> Report:
    report = Report(batch=True)
    try:
        # A batch an earlier run submitted is already paid for: collect it first.
        for batch_id in open_batches(conn):
            _collect(conn, client, batch_id, report, poll_seconds, sleep)

        skip_untaggable(conn)
        ids = pending_ids(conn, limit)
        if budget_usd is not None:
            affordable = max(0, int((budget_usd - report.cost_usd) / next_photo_cost(report)))
            if affordable < len(ids):
                ids = ids[:affordable]
                report.stopped = f"budget of US${budget_usd:.2f}: sent {affordable} photos"

        requests, sent = [], []
        for photo_id in ids:
            thumb = thumb_dir / f"{photo_id}.jpg"
            if not thumb.exists():
                result = LabelResult(photo_id, error="thumbnail missing")
                report.results.append(result)
                _apply(conn, result)
                continue
            requests.append(vision.batch_request(thumb, photo_id))
            sent.append(photo_id)
        if not requests:
            return report

        batch = client.messages.batches.create(requests=requests)
        conn.execute(
            "UPDATE photos SET tag_status = 'queued', tag_batch_id = %s WHERE id = ANY(%s)", (batch.id, sent)
        )
        conn.commit()
        _collect(conn, client, batch.id, report, poll_seconds, sleep)
        return report
    finally:
        record_usage(conn, report)


# --- command line ------------------------------------------------------------------


def print_progress(conn: psycopg.Connection) -> None:
    p = progress(conn)
    print(
        f"tagged {p['tagged']}, pending {p['pending']}, queued {p['queued']}, failed {p['failed']},"
        f" skipped {p['skipped']} (screenshots and videos); spent so far US${p['spent_usd']:.4f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--budget", type=float, help="stop before spending more than this many US dollars")
    parser.add_argument("--batch", action="store_true", help="Message Batches API: half price, takes minutes")
    parser.add_argument("--limit", type=int, help="label at most this many photos")
    parser.add_argument("--retry-failed", action="store_true", help="put photos that failed 3 times back in the queue")
    parser.add_argument("--status", action="store_true", help="only show progress")
    args = parser.parse_args()

    with connect() as conn:
        if args.retry_failed:
            print(f"re-queued {retry_failed(conn)} failed photos")
        if args.status or args.retry_failed:
            print_progress(conn)
            return
        client = anthropic.Anthropic()
        report = Report(batch=args.batch)
        try:
            if args.batch:
                print("Submitting a batch; waiting for it (usually minutes, Ctrl-C is safe)...")
                report = run_batch(conn, client, args.limit, budget_usd=args.budget)
            else:
                report = run(conn, client, args.limit, budget_usd=args.budget)
        except KeyboardInterrupt:
            print("\nStopped. Labels so far are saved; a submitted batch is collected on the next run.")
        except anthropic.AuthenticationError:
            raise SystemExit("Claude API sign-in failed: run `ant auth login`, then try again.")
        except anthropic.APIConnectionError:
            raise SystemExit("Could not reach the Claude API: check the network, then run again to continue.")
        done = sum(1 for r in report.results if r.label)
        failed = [r for r in report.results if not r.label]
        print(f"labelled {done}, failed {len(failed)}; this run US${report.cost_usd:.4f}"
              f" ({report.input_tokens} in / {report.output_tokens} out tokens, {settings.vision_model})")
        for r in failed[:20]:
            print(f"  #{r.photo_id}: {r.error}")
        if report.stopped:
            print(f"stopped early: {report.stopped}")
        print_progress(conn)


if __name__ == "__main__":
    main()
