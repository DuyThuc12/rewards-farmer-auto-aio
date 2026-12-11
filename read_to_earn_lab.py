"""Standalone mobile perks runner for single-account testing (default: r2e-test).

Runs mobile Daily Check-In ("điểm danh") and Read-to-Earn sequentially using
`data-dir-r2e/`, shares one `run_lock` and OAuth token cache, prints a summary,
and appends one JSON line per run to `runs/r2e/<YYYY-MM-DD>.jsonl`.
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
import time

import requests

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(CURRENT_DIR, "src")
if SRC_DIR not in sys.path:
	sys.path.insert(0, SRC_DIR)

import dotenv  # noqa: E402

import accounts  # noqa: E402
import browser  # noqa: E402
import constants  # noqa: E402
import daily_checkin  # noqa: E402
import log_utils  # noqa: E402
import read_to_earn  # noqa: E402
import run_lock  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_ACCOUNT = "r2e-test"
DEFAULT_USER_DATA_DIR = os.path.join(constants.REPO_ROOT, "data-dir-r2e")
DEFAULT_RUNS_DIR = os.path.join(constants.RUNS_DIR, "r2e")

_AUTH_RETRY_REASONS = ("no_auth_token", "unauthorized", "auth_blocked", "auth_failed")


@dataclass(frozen=True)
class LabRunSummary:
	"""Combined outcome of a mobile perks lab invocation."""

	account: str
	checkin: daily_checkin.DailyCheckInResult
	read_to_earn: read_to_earn.ReadToEarnResult
	points_before: int | None
	points_after: int | None
	points_earned: int
	duration: float
	errors: tuple[str, ...]
	record_path: Path | None = None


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


def _disabled_checkin_result() -> daily_checkin.DailyCheckInResult:
	return daily_checkin.DailyCheckInResult(skipped=True, reason="disabled_by_flag")


def _disabled_read_result() -> read_to_earn.ReadToEarnResult:
	return read_to_earn.ReadToEarnResult(skipped=True, reason="disabled_by_flag")


def _checkin_dict(res: daily_checkin.DailyCheckInResult) -> dict:
	return {
		"checked_in": res.checked_in,
		"points_earned": res.points_earned,
		"progress_before": list(res.progress_before) if res.progress_before is not None else None,
		"progress_after": list(res.progress_after) if res.progress_after is not None else None,
		"completed": res.completed,
		"skipped": res.skipped,
		"reason": res.reason,
		"errors": list(res.errors),
	}


def _read_dict(res: read_to_earn.ReadToEarnResult) -> dict:
	return {
		"articles": res.articles_read,
		"points_earned": res.points_earned,
		"progress_before": list(res.progress_before) if res.progress_before is not None else None,
		"progress_after": list(res.progress_after) if res.progress_after is not None else None,
		"completed": res.completed,
		"skipped": res.skipped,
		"reason": res.reason,
		"errors": list(res.errors),
	}


def _compute_overall_totals(
	checkin_res: daily_checkin.DailyCheckInResult,
	read_res: read_to_earn.ReadToEarnResult,
	extra_errors: list[str],
	*,
	run_checkin: bool,
	run_read: bool,
) -> tuple[int | None, int | None, int, tuple[str, ...]]:
	points_before = None
	if run_checkin and checkin_res.points_before is not None:
		points_before = checkin_res.points_before
	elif run_read and read_res.points_before is not None:
		points_before = read_res.points_before

	points_after = None
	if run_read and read_res.points_after is not None:
		points_after = read_res.points_after
	elif run_checkin and checkin_res.points_after is not None:
		points_after = checkin_res.points_after

	points_earned = (checkin_res.points_earned if run_checkin else 0) + (read_res.points_earned if run_read else 0)
	if points_before is not None and points_after is not None and points_after >= points_before:
		points_earned = max(points_earned, points_after - points_before)

	all_errors: list[str] = []
	for err in (*checkin_res.errors, *read_res.errors, *extra_errors):
		if err and err not in all_errors:
			all_errors.append(err)

	return points_before, points_after, points_earned, tuple(all_errors)


def append_run_record(
	runs_dir: str | Path,
	account_name: str,
	read_result: read_to_earn.ReadToEarnResult,
	duration_seconds: float,
	*,
	checkin_result: daily_checkin.DailyCheckInResult | None = None,
	points_before: int | None = None,
	points_after: int | None = None,
	points_earned: int | None = None,
	errors: tuple[str, ...] | list[str] | None = None,
	now: datetime | None = None,
) -> Path:
	"""Append one redacted JSON line for this run to `<runs_dir>/<YYYY-MM-DD>.jsonl`."""
	now = now or datetime.now(timezone.utc)
	date_str = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
	out_dir = Path(runs_dir)
	out_dir.mkdir(parents=True, exist_ok=True)
	out_path = out_dir / f"{date_str}.jsonl"

	checkin_res = checkin_result if checkin_result is not None else _disabled_checkin_result()
	if points_before is None:
		points_before = checkin_res.points_before if checkin_res.points_before is not None else read_result.points_before
	if points_after is None:
		points_after = read_result.points_after if read_result.points_after is not None else checkin_res.points_after
	if points_earned is None:
		points_earned = checkin_res.points_earned + read_result.points_earned

	combined_errors = list(errors) if errors is not None else list(dict.fromkeys((*checkin_res.errors, *read_result.errors)))

	record = {
		"date": date_str,
		"timestamp": now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
		"account": account_name,
		"points_before": points_before,
		"points_after": points_after,
		"points_earned": points_earned,
		"articles": read_result.articles_read,
		"checkin": _checkin_dict(checkin_res),
		"read_to_earn": _read_dict(read_result),
		"duration": round(max(0.0, duration_seconds), 3),
		"errors": combined_errors,
	}
	with out_path.open("a", encoding="utf-8") as handle:
		handle.write(json.dumps(record, ensure_ascii=False) + "\n")
	return out_path


def _execute_tasks_with_target(
	target: object,
	*,
	session: requests.Session,
	account: accounts.Account,
	country: str,
	max_articles: int,
	run_checkin: bool,
	run_read: bool,
	checkin_res: daily_checkin.DailyCheckInResult | None,
	read_res: read_to_earn.ReadToEarnResult | None,
) -> tuple[daily_checkin.DailyCheckInResult, read_to_earn.ReadToEarnResult]:
	if run_checkin and checkin_res is None:
		checkin_res = daily_checkin.run_daily_checkin(
			target,
			account,
			country=country,
			session=session,
		)
	elif checkin_res is None:
		checkin_res = _disabled_checkin_result()

	if run_read and read_res is None:
		read_res = read_to_earn.run_read_to_earn(
			target,
			account,
			max_articles=max_articles,
			country=country,
			session=session,
		)
	elif read_res is None:
		read_res = _disabled_read_result()

	return checkin_res, read_res


def run_lab(
	*,
	account_name: str = DEFAULT_ACCOUNT,
	user_data_dir: str = DEFAULT_USER_DATA_DIR,
	profile_dir: str | None = None,
	runs_dir: str = DEFAULT_RUNS_DIR,
	max_articles: int = 10,
	country: str = read_to_earn.DEFAULT_COUNTRY,
	headless: bool | None = None,
	force_browser: bool = False,
	run_checkin: bool = True,
	run_read: bool = True,
) -> LabRunSummary:
	"""Run mobile Daily Check-In and Read-to-Earn for a single lab account."""
	if profile_dir:
		if not accounts.directory_name_is_valid(account_name):
			raise ValueError(f"Invalid account directory name: {account_name!r}")
		account = accounts.Account(
			name=account_name,
			user_data_dir=profile_dir,
			profile_name=accounts.PROFILE_NAME,
		)
		lock_dir = profile_dir
	else:
		account = _resolve_single_account(account_name, user_data_dir)
		lock_dir = user_data_dir

	started_at = time.monotonic()
	session = requests.Session()
	extra_errors: list[str] = []

	checkin_res: daily_checkin.DailyCheckInResult | None = None if run_checkin else _disabled_checkin_result()
	read_res: read_to_earn.ReadToEarnResult | None = None if run_read else _disabled_read_result()

	prev_token_cache_dir = os.environ.get(read_to_earn.TOKEN_CACHE_DIR_ENV_VAR)
	if profile_dir:
		os.environ[read_to_earn.TOKEN_CACHE_DIR_ENV_VAR] = user_data_dir

	try:
		if (run_checkin or run_read) and not force_browser and read_to_earn.has_usable_cached_token(account):
			if run_checkin:
				candidate = daily_checkin.run_daily_checkin(session, account, country=country)
				if candidate.reason not in _AUTH_RETRY_REASONS:
					checkin_res = candidate
			if run_read and (not run_checkin or checkin_res is not None):
				candidate_read = read_to_earn.run_read_to_earn(
					session,
					account,
					max_articles=max_articles,
					country=country,
				)
				if candidate_read.reason not in _AUTH_RETRY_REASONS:
					read_res = candidate_read

		needs_browser = (run_checkin and checkin_res is None) or (run_read and read_res is None)
		if needs_browser:
			if not Path(account.user_data_dir).exists():
				missing_err = f"Profile directory does not exist: {account.user_data_dir}"
				extra_errors.append(missing_err)
				if checkin_res is None:
					checkin_res = daily_checkin.DailyCheckInResult(skipped=True, reason="profile_missing", errors=(missing_err,))
				if read_res is None:
					read_res = read_to_earn.ReadToEarnResult(skipped=True, reason="profile_missing", errors=(missing_err,))
			else:
				active_lock = run_lock.status(lock_dir)
				if active_lock is not None:
					lock_err = (
						f"run_lock active in {lock_dir} "
						f"(owner={active_lock.owner}, pid={active_lock.pid}, account={active_lock.account})"
					)
					extra_errors.append(lock_err)
					if checkin_res is None:
						checkin_res = daily_checkin.DailyCheckInResult(skipped=True, reason="run_lock_active", errors=(lock_err,))
					if read_res is None:
						read_res = read_to_earn.ReadToEarnResult(skipped=True, reason="run_lock_active", errors=(lock_err,))
				else:
					lock = run_lock.acquire("read_to_earn_lab", account=account.name, directory=lock_dir)
					if lock is None:
						busy_err = f"Could not acquire run_lock in {lock_dir}"
						extra_errors.append(busy_err)
						if checkin_res is None:
							checkin_res = daily_checkin.DailyCheckInResult(skipped=True, reason="run_lock_busy", errors=(busy_err,))
						if read_res is None:
							read_res = read_to_earn.ReadToEarnResult(skipped=True, reason="run_lock_busy", errors=(busy_err,))
					else:
						driver = None
						prev_headless = os.environ.get("REWARDS_HEADLESS")
						try:
							if headless is not None:
								os.environ["REWARDS_HEADLESS"] = "1" if headless else "0"
							driver = browser.start_driver(account)
							if driver is None:
								start_err = "Edge driver failed to start"
								extra_errors.append(start_err)
								if checkin_res is None:
									checkin_res = daily_checkin.DailyCheckInResult(skipped=True, reason="browser_start_failed", errors=(start_err,))
								if read_res is None:
									read_res = read_to_earn.ReadToEarnResult(skipped=True, reason="browser_start_failed", errors=(start_err,))
							else:
								checkin_res, read_res = _execute_tasks_with_target(
									driver,
									session=session,
									account=account,
									country=country,
									max_articles=max_articles,
									run_checkin=run_checkin,
									run_read=run_read,
									checkin_res=checkin_res,
									read_res=read_res,
								)
						except Exception as exc:
							lab_err = f"{type(exc).__name__}: {log_utils.exception_summary(exc)}"
							extra_errors.append(lab_err)
							if checkin_res is None:
								checkin_res = daily_checkin.DailyCheckInResult(skipped=True, reason="lab_error", errors=(lab_err,))
							if read_res is None:
								read_res = read_to_earn.ReadToEarnResult(skipped=True, reason="lab_error", errors=(lab_err,))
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
	finally:
		if profile_dir:
			if prev_token_cache_dir is None:
				os.environ.pop(read_to_earn.TOKEN_CACHE_DIR_ENV_VAR, None)
			else:
				os.environ[read_to_earn.TOKEN_CACHE_DIR_ENV_VAR] = prev_token_cache_dir

	assert checkin_res is not None
	assert read_res is not None
	duration = time.monotonic() - started_at
	points_before, points_after, points_earned, all_errors = _compute_overall_totals(
		checkin_res,
		read_res,
		extra_errors,
		run_checkin=run_checkin,
		run_read=run_read,
	)
	record_path = append_run_record(
		runs_dir,
		account.name,
		read_res,
		duration,
		checkin_result=checkin_res,
		points_before=points_before,
		points_after=points_after,
		points_earned=points_earned,
		errors=all_errors,
	)
	return LabRunSummary(
		account=account.name,
		checkin=checkin_res,
		read_to_earn=read_res,
		points_before=points_before,
		points_after=points_after,
		points_earned=points_earned,
		duration=round(max(0.0, duration), 3),
		errors=all_errors,
		record_path=record_path,
	)


def _format_checkin_status(res: daily_checkin.DailyCheckInResult) -> str:
	if res.checked_in:
		return f"checked in (+{res.points_earned} pts, progress={res.progress_after})"
	if res.completed and res.skipped:
		return f"already checked in today ({res.progress_after})"
	if res.skipped:
		return f"skipped ({res.reason})"
	return f"not credited (reason={res.reason})"


def _format_read_status(res: read_to_earn.ReadToEarnResult) -> str:
	if res.articles_read > 0:
		return f"{res.articles_read} articles (+{res.points_earned} pts, progress={res.progress_after}, completed={res.completed})"
	if res.completed and res.skipped:
		return f"already completed ({res.progress_after})"
	if res.skipped:
		return f"skipped ({res.reason})"
	return f"0 articles (reason={res.reason})"


def print_summary(summary: LabRunSummary) -> None:
	print()
	print("=" * 60)
	print(f"  MOBILE PERKS LAB SUMMARY ({summary.account})")
	print("=" * 60)
	print(f"  Daily Check-In : {_format_checkin_status(summary.checkin)}")
	print(f"  Read-to-Earn   : {_format_read_status(summary.read_to_earn)}")
	print(f"  Balance        : {summary.points_before} -> {summary.points_after} (+{summary.points_earned} pts)")
	print(f"  Duration       : {summary.duration:.2f}s")
	if summary.errors:
		print(f"  Errors         : {len(summary.errors)} ({'; '.join(summary.errors)})")
	print(f"  Log file       : {summary.record_path}")
	print("=" * 60)


def main(argv: list[str] | None = None) -> int:
	if os.path.isfile(constants.DOTENV_PATH):
		dotenv.load_dotenv(constants.DOTENV_PATH)

	log_utils.setup_logging()

	parser = argparse.ArgumentParser(description="Standalone mobile Daily Check-In + Read-to-Earn lab runner.")
	parser.add_argument("--account", default=DEFAULT_ACCOUNT, help="Account profile name (default: r2e-test)")
	parser.add_argument("--user-data-dir", default=DEFAULT_USER_DATA_DIR, help="Root profile directory (default: data-dir-r2e)")
	parser.add_argument("--profile-dir", default=None, help="Direct Edge profile root dir (e.g. ..\\rewards-farmer\\data-dir) to reuse existing sign-in while storing token cache in --user-data-dir")
	parser.add_argument("--runs-dir", default=DEFAULT_RUNS_DIR, help="Directory for JSONL logs (default: runs/r2e)")
	parser.add_argument("--max-articles", type=int, default=10, help="Maximum articles to read (default: 10)")
	parser.add_argument("--country", default=read_to_earn.DEFAULT_COUNTRY, help="Country code for activities API (default: vn)")
	parser.add_argument("--headless", action="store_true", help="Run Edge headless when OAuth browser sign-in is needed")
	parser.add_argument("--force-browser", action="store_true", help="Force OAuth refresh via Edge even if a cached token exists")
	parser.add_argument("--no-checkin", action="store_true", help="Skip mobile Daily Check-In")
	parser.add_argument("--no-read", action="store_true", help="Skip Read-to-Earn")
	args = parser.parse_args(argv)

	try:
		summary = run_lab(
			account_name=args.account,
			user_data_dir=args.user_data_dir,
			profile_dir=args.profile_dir,
			runs_dir=args.runs_dir,
			max_articles=args.max_articles,
			country=args.country,
			headless=True if args.headless else None,
			force_browser=args.force_browser,
			run_checkin=not args.no_checkin,
			run_read=not args.no_read,
		)
	except ValueError as exc:
		logger.error("[FAIL] %s", exc)
		return 2

	print_summary(summary)
	any_progress = (
		summary.checkin.checked_in
		or summary.checkin.completed
		or summary.read_to_earn.articles_read > 0
		or summary.read_to_earn.completed
	)
	return 1 if summary.errors and not any_progress else 0


if __name__ == "__main__":
	sys.exit(main())
