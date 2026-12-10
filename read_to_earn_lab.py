"""Standalone Read-to-Earn runner for single-account testing (default: r2e-test).

Uses `data-dir-r2e/` by default, respects `src/run_lock.py`, and appends one
JSON line per run to `runs/r2e/<YYYY-MM-DD>.jsonl`.
"""

import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
import time

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(CURRENT_DIR, "src")
if SRC_DIR not in sys.path:
	sys.path.insert(0, SRC_DIR)

import dotenv  # noqa: E402

import accounts  # noqa: E402
import browser  # noqa: E402
import constants  # noqa: E402
import log_utils  # noqa: E402
import read_to_earn  # noqa: E402
import run_lock  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_ACCOUNT = "r2e-test"
DEFAULT_USER_DATA_DIR = os.path.join(constants.REPO_ROOT, "data-dir-r2e")
DEFAULT_RUNS_DIR = os.path.join(constants.RUNS_DIR, "r2e")


def _resolve_single_account(account_name: str, user_data_dir: str) -> accounts.Account:
	if not accounts.directory_name_is_valid(account_name):
		raise ValueError(f"Invalid account directory name: {account_name!r}")
	root = os.path.realpath(user_data_dir)
	profile_dir = os.path.join(user_data_dir, account_name)
	resolved = os.path.realpath(profile_dir)
	if os.path.commonpath([root, resolved]) != root or resolved == root:
		raise ValueError(f"Account path {account_name!r} resolves outside {user_data_dir!r}")
	return accounts.Account(
		name=account_name,
		user_data_dir=profile_dir,
		profile_name=accounts.PROFILE_NAME,
	)


def append_run_record(
	runs_dir: str | Path,
	account_name: str,
	result: read_to_earn.ReadToEarnResult,
	duration_seconds: float,
	*,
	now: datetime | None = None,
) -> Path:
	"""Append one redacted JSON line for this run to `<runs_dir>/<YYYY-MM-DD>.jsonl`."""
	now = now or datetime.now(timezone.utc)
	date_str = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
	out_dir = Path(runs_dir)
	out_dir.mkdir(parents=True, exist_ok=True)
	out_path = out_dir / f"{date_str}.jsonl"

	record = {
		"date": date_str,
		"timestamp": now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
		"account": account_name,
		"points_before": result.points_before,
		"points_after": result.points_after,
		"articles": result.articles_read,
		"points_earned": result.points_earned,
		"progress_before": list(result.progress_before) if result.progress_before is not None else None,
		"progress_after": list(result.progress_after) if result.progress_after is not None else None,
		"completed": result.completed,
		"skipped": result.skipped,
		"reason": result.reason,
		"duration": round(max(0.0, duration_seconds), 3),
		"errors": list(result.errors),
	}
	with out_path.open("a", encoding="utf-8") as handle:
		handle.write(json.dumps(record, ensure_ascii=False) + "\n")
	return out_path


def run_lab(
	*,
	account_name: str = DEFAULT_ACCOUNT,
	user_data_dir: str = DEFAULT_USER_DATA_DIR,
	runs_dir: str = DEFAULT_RUNS_DIR,
	max_articles: int = 10,
	country: str = read_to_earn.DEFAULT_COUNTRY,
	headless: bool | None = None,
	force_browser: bool = False,
) -> tuple[read_to_earn.ReadToEarnResult, Path]:
	"""Run Read-to-Earn for a single lab account and record the result to JSONL."""
	account = _resolve_single_account(account_name, user_data_dir)
	started_at = time.monotonic()

	if not force_browser and read_to_earn.has_usable_cached_token(account):
		result = read_to_earn.run_read_to_earn(
			None,
			account,
			max_articles=max_articles,
			country=country,
		)
		# If token refresh failed or returned 401 without a driver, fall back to Edge OAuth.
		if result.reason not in ("no_auth_token", "unauthorized", "auth_blocked", "auth_failed"):
			record_path = append_run_record(runs_dir, account.name, result, time.monotonic() - started_at)
			return result, record_path

	if not Path(account.user_data_dir).exists():
		result = read_to_earn.ReadToEarnResult(
			skipped=True,
			reason="profile_missing",
			errors=(f"Profile directory does not exist: {account.user_data_dir}",),
		)
		record_path = append_run_record(runs_dir, account.name, result, time.monotonic() - started_at)
		return result, record_path

	active_lock = run_lock.status(user_data_dir)
	if active_lock is not None:
		result = read_to_earn.ReadToEarnResult(
			skipped=True,
			reason="run_lock_active",
			errors=(
				f"run_lock active in {user_data_dir} "
				f"(owner={active_lock.owner}, pid={active_lock.pid}, account={active_lock.account})",
			),
		)
		record_path = append_run_record(runs_dir, account.name, result, time.monotonic() - started_at)
		return result, record_path

	lock = run_lock.acquire("read_to_earn_lab", account=account.name, directory=user_data_dir)
	if lock is None:
		result = read_to_earn.ReadToEarnResult(
			skipped=True,
			reason="run_lock_busy",
			errors=(f"Could not acquire run_lock in {user_data_dir}",),
		)
		record_path = append_run_record(runs_dir, account.name, result, time.monotonic() - started_at)
		return result, record_path

	driver = None
	prev_headless = os.environ.get("REWARDS_HEADLESS")
	try:
		if headless is not None:
			os.environ["REWARDS_HEADLESS"] = "1" if headless else "0"
		driver = browser.start_driver(account)
		if driver is None:
			result = read_to_earn.ReadToEarnResult(
				skipped=True,
				reason="browser_start_failed",
				errors=("Edge driver failed to start",),
			)
		else:
			result = read_to_earn.run_read_to_earn(
				driver,
				account,
				max_articles=max_articles,
				country=country,
			)
	except Exception as exc:
		result = read_to_earn.ReadToEarnResult(
			skipped=True,
			reason="lab_error",
			errors=(f"{type(exc).__name__}: {log_utils.exception_summary(exc)}",),
		)
	finally:
		if headless is not None:
			if prev_headless is None:
				os.environ.pop("REWARDS_HEADLESS", None)
			else:
				os.environ["REWARDS_HEADLESS"] = prev_headless
		if driver is not None:
			try:
				driver.quit()
			except Exception as exc:
				logger.warning("Driver cleanup error: %s", log_utils.exception_summary(exc))
		lock.release()

	record_path = append_run_record(runs_dir, account.name, result, time.monotonic() - started_at)
	return result, record_path


def main(argv: list[str] | None = None) -> int:
	if os.path.isfile(constants.DOTENV_PATH):
		dotenv.load_dotenv(constants.DOTENV_PATH)

	log_utils.setup_logging()

	parser = argparse.ArgumentParser(description="Standalone Read-to-Earn lab runner.")
	parser.add_argument("--account", default=DEFAULT_ACCOUNT, help="Account profile name (default: r2e-test)")
	parser.add_argument("--user-data-dir", default=DEFAULT_USER_DATA_DIR, help="Root profile directory (default: data-dir-r2e)")
	parser.add_argument("--runs-dir", default=DEFAULT_RUNS_DIR, help="Directory for JSONL logs (default: runs/r2e)")
	parser.add_argument("--max-articles", type=int, default=10, help="Maximum articles to read (default: 10)")
	parser.add_argument("--country", default=read_to_earn.DEFAULT_COUNTRY, help="Country code for activities API (default: vn)")
	parser.add_argument("--headless", action="store_true", help="Run Edge headless when OAuth browser sign-in is needed")
	parser.add_argument("--force-browser", action="store_true", help="Force OAuth refresh via Edge even if a cached token exists")
	args = parser.parse_args(argv)

	try:
		result, record_path = run_lab(
			account_name=args.account,
			user_data_dir=args.user_data_dir,
			runs_dir=args.runs_dir,
			max_articles=args.max_articles,
			country=args.country,
			headless=True if args.headless else None,
			force_browser=args.force_browser,
		)
	except ValueError as exc:
		logger.error("[FAIL] %s", exc)
		return 2

	logger.info(
		"Read-to-Earn (%s): points=%s->%s articles=%d earned=%d completed=%s skipped=%s reason=%s log=%s",
		args.account,
		result.points_before,
		result.points_after,
		result.articles_read,
		result.points_earned,
		result.completed,
		result.skipped,
		result.reason,
		record_path,
	)
	return 1 if result.errors and result.articles_read == 0 and not result.completed else 0


if __name__ == "__main__":
	sys.exit(main())
