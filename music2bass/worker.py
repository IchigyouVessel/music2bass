from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from .config import Settings
from .database import claim_next_job, init_db, recover_interrupted_jobs
from .pipeline import process_job


def configure_worker_logging(settings: Settings) -> None:
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = settings.logs_dir / "worker.log"
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [pid=%(process)d] %(name)s: %(message)s"
    )
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)


def run_worker(settings: Settings, *, once: bool = False, poll_override: float | None = None) -> int:
    init_db(settings)
    configure_worker_logging(settings)
    logger = logging.getLogger("music2bass.worker")
    recovered = recover_interrupted_jobs(settings)
    if recovered:
        logger.warning("Marked interrupted jobs as failed on startup: %s", ", ".join(recovered))
    poll = float(poll_override if poll_override is not None else settings.worker_poll_sec)
    logger.info(
        "Worker started: pid=%s data_dir=%s once=%s poll=%.2fs single-worker",
        os.getpid(),
        settings.data_dir,
        once,
        poll,
    )
    processed = 0
    try:
        while True:
            job = claim_next_job(settings)
            if job is None:
                if once:
                    break
                time.sleep(max(0.1, poll))
                continue
            processed += 1
            logger.info("Claimed job %s mode=%s", job["id"], job["mode"])
            try:
                ok = process_job(settings, job["id"])
                logger.info("Finished job %s ok=%s", job["id"], ok)
            except Exception:
                logger.exception("Unhandled exception outside pipeline for job %s", job["id"])
            if once:
                break
    except KeyboardInterrupt:
        logger.info("Worker interrupted; exiting")
    logger.info("Worker stopped after processing %d job(s)", processed)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Music2Bass persistent SQLite queue worker")
    parser.add_argument("--once", action="store_true", help="Claim/process at most one queued job, then exit")
    parser.add_argument("--poll", type=float, default=None, help="Override queue poll interval in seconds")
    parser.add_argument("--data-dir", type=str, default=None, help="Override M2B_DATA_DIR")
    args = parser.parse_args(argv)
    settings = Settings.from_env(data_dir=Path(args.data_dir) if args.data_dir else None)
    return run_worker(settings, once=args.once, poll_override=args.poll)


if __name__ == "__main__":
    raise SystemExit(main())

