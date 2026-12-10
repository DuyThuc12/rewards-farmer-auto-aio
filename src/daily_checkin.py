"""Microsoft Rewards mobile Daily Check-In ("điểm danh") via OAuth dapi API."""

from dataclasses import dataclass
from datetime import datetime
import logging
import os
import re
import time
from typing import Any, Callable
import uuid

import requests
from selenium.webdriver.common.by import By

import accounts
import log_utils
import read_to_earn

logger = logging.getLogger(__name__)

ENV_VAR = "DAILY_CHECKIN"
DEFAULT_OFFER_ID = "Gamification_Sapphire_DailyCheckIn"
DEFAULT_APP_ID = "SAAndroid/29.2.421007305"
DEFAULT_ACTIVITY_TYPE = 101

CHECKIN_LABELS = (
	"daily check-in",
	"daily checkin",
	"bing app streak",
	"check-in",
	"điểm danh",
	"diem danh",
)

_FRACTIONAL_SECONDS = re.compile(r"\.(\d{6})\d+")


@dataclass(frozen=True)
class DailyCheckInResult:
	"""Summary of a single mobile Daily Check-In run for one account."""

	points_before: int | None = None
	points_after: int | None = None
	progress_before: tuple[int, int] | None = None
	progress_after: tuple[int, int] | None = None
	checked_in: bool = False
	points_earned: int = 0
	completed: bool = False
	skipped: bool = False
	reason: str | None = None
	errors: tuple[str, ...] = ()


def is_daily_checkin_enabled() -> bool:
	"""Return whether DAILY_CHECKIN is enabled in the environment (default False)."""
	return os.environ.get(ENV_VAR, "").strip().lower() in ("1", "true", "yes")


def parse_checkin_progress_from_text(text: str) -> tuple[int, int] | None:
	"""Parse (done, max) for Daily Check-In from UI text, or None if absent."""
	if not text:
		return None

	lines = [line.strip() for line in text.splitlines() if line.strip()]
	for i, line in enumerate(lines):
		line_lower = line.lower()
		if any(label in line_lower for label in CHECKIN_LABELS):
			for candidate in lines[i:i + 4]:
				match = re.search(r"([\d,]+)\s*/\s*([\d,]+)", candidate)
				if match:
					done = int(match.group(1).replace(",", ""))
					total = int(match.group(2).replace(",", ""))
					return done, total

	return None


def find_daily_checkin_promotion(payload: dict[str, Any] | list[dict[str, Any]]) -> dict[str, Any] | None:
	"""Locate the mobile Daily Check-In promotion from a `/dapi/me` payload or list."""
	promotions = read_to_earn.extract_promotions_list(payload)
	if not promotions:
		return None

	for promo in promotions:
		name = str(promo.get("name") or "").lower()
		attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
		offerid = str(attrs.get("offerid") or "").lower()
		promo_type = str(attrs.get("type") or "").lower()
		if (
			promo_type == "checkin"
			or "dailycheckin" in name
			or "dailycheckin" in offerid
		):
			return promo

	return None


def parse_checkin_progress_from_promotions(payload: dict[str, Any] | list[dict[str, Any]]) -> tuple[int, int] | None:
	"""Parse `(progress, max)` from the Daily Check-In promotion in `/dapi/me`."""
	promo = find_daily_checkin_promotion(payload)
	if not promo:
		return None

	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	progress = read_to_earn.parse_int(attrs.get("progress"))
	if progress is None:
		progress = read_to_earn.parse_int(promo.get("activityProgress"))
	max_val = read_to_earn.parse_int(attrs.get("max"))
	if max_val is None:
		max_val = read_to_earn.parse_int(promo.get("activityProgressMax"))

	if progress is not None and max_val is not None:
		return progress, max_val
	return None


def _parse_iso_datetime(raw: str) -> datetime | None:
	cleaned = (raw or "").strip()
	if not cleaned:
		return None
	if cleaned.endswith("Z"):
		cleaned = cleaned[:-1] + "+00:00"
	# Normalize .NET 7-digit fractional seconds to microsecond precision.
	cleaned = _FRACTIONAL_SECONDS.sub(r".\1", cleaned)
	try:
		return datetime.fromisoformat(cleaned)
	except ValueError:
		return None


def _local_now(now: datetime | None = None) -> datetime:
	if now is None:
		return datetime.now().astimezone()
	if now.tzinfo is None:
		return now.astimezone()
	return now


def _format_timezone_offset(dt: datetime) -> str:
	offset = dt.utcoffset()
	if offset is None:
		return "+00:00:00"
	total_seconds = int(offset.total_seconds())
	sign = "+" if total_seconds >= 0 else "-"
	total_seconds = abs(total_seconds)
	hours, rem = divmod(total_seconds, 3600)
	minutes, seconds = divmod(rem, 60)
	return f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"


def is_checked_in_today(promo: dict[str, Any], *, now: datetime | None = None) -> bool:
	"""Return True if the promotion shows check-in already completed for local today.

	`attributes.complete` remains "False" even after a successful daily check-in,
	so `attributes.last_updated` converted to local timezone is authoritative.
	"""
	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	if str(attrs.get("complete") or "").strip().lower() == "true":
		return True

	last_updated_raw = str(attrs.get("last_updated") or "").strip()
	if not last_updated_raw:
		return False

	parsed = _parse_iso_datetime(last_updated_raw)
	if parsed is None or parsed.year < 1970:
		return False

	local_today = _local_now(now)
	if parsed.tzinfo is None:
		parsed_local = parsed.replace(tzinfo=local_today.tzinfo)
	else:
		parsed_local = parsed.astimezone(local_today.tzinfo)
	return parsed_local.date() >= local_today.date()


def read_checkin_progress(source: Any, *, access_token: str | None = None) -> tuple[int, int] | None:
	"""Read Daily Check-In `(progress, max)` from text, JSON, session, or driver."""
	if source is None:
		return None

	if isinstance(source, str):
		return parse_checkin_progress_from_text(source)

	if isinstance(source, (dict, list)):
		return parse_checkin_progress_from_promotions(source)

	if hasattr(source, "find_elements"):
		try:
			own_text = getattr(source, "text", "") or ""
			parsed = parse_checkin_progress_from_text(own_text)
			if parsed is not None:
				return parsed

			for body in source.find_elements(By.TAG_NAME, "body"):
				parsed = parse_checkin_progress_from_text(getattr(body, "text", "") or "")
				if parsed is not None:
					return parsed
		except Exception as exc:
			logger.debug("Failed reading Daily Check-In progress from driver: %s", log_utils.exception_summary(exc))
		return None

	if hasattr(source, "get"):
		token = access_token or read_to_earn._token_from_session_headers(source)
		if not token:
			return None
		try:
			resp = source.get(
				read_to_earn.DAPI_ME_URL,
				params=read_to_earn.DAPI_ME_PARAMS,
				headers=read_to_earn.api_headers(token),
				timeout=read_to_earn.REQUEST_TIMEOUT_SECONDS,
			)
			if resp.status_code == 200:
				return parse_checkin_progress_from_promotions(resp.json())
		except Exception as exc:
			logger.debug("Failed reading Daily Check-In progress from API session: %s", log_utils.exception_summary(exc))

	return None


def _run_daily_checkin_impl(
	driver_or_session: Any,
	account: accounts.Account | None = None,
	*,
	country: str | None = None,
	session: Any = None,
	access_token: str | None = None,
	now: datetime | None = None,
	sleep_fn: Callable[[float], None] = time.sleep,
	max_retries: int = read_to_earn.DEFAULT_MAX_RETRIES,
) -> DailyCheckInResult:
	if hasattr(driver_or_session, "get") and hasattr(driver_or_session, "post"):
		http_session = driver_or_session
		driver = None
	else:
		driver = driver_or_session
		http_session = session if session is not None else requests.Session()

	errors: list[str] = []
	target_country = (country or read_to_earn._default_country()).strip().lower() or read_to_earn.DEFAULT_COUNTRY
	account_label = getattr(account, "name", None) or "unknown"

	token_data, auth_err, reason_code = read_to_earn.resolve_initial_token(
		session=http_session,
		driver=driver,
		account=account,
		explicit_token=access_token,
		sleep_fn=sleep_fn,
	)
	if not token_data or not token_data.get("access_token"):
		if auth_err:
			logger.warning("Daily Check-In skipped for %s: %s", account_label, auth_err)
			errors.append(auth_err)
		return DailyCheckInResult(
			skipped=True,
			reason=reason_code or "no_auth_token",
			errors=tuple(errors),
		)

	current_token = str(token_data["access_token"])
	status_code, me_body, me_err = read_to_earn.fetch_me(
		http_session,
		current_token,
		max_retries=max_retries,
		sleep_fn=sleep_fn,
	)
	if status_code == 401:
		refreshed, reauth_err = read_to_earn.reauthorize_token(
			session=http_session,
			driver=driver,
			account=account,
			token_data=token_data,
			sleep_fn=sleep_fn,
		)
		if refreshed and refreshed.get("access_token"):
			token_data = refreshed
			current_token = str(refreshed["access_token"])
			status_code, me_body, me_err = read_to_earn.fetch_me(
				http_session,
				current_token,
				max_retries=max_retries,
				sleep_fn=sleep_fn,
			)
		elif reauth_err:
			me_err = reauth_err

	if status_code != 200 or me_body is None:
		err_msg = me_err or f"Failed to query /dapi/me (status={status_code})"
		logger.warning("Daily Check-In failed for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		reason = "unauthorized" if status_code == 401 else "me_failed"
		return DailyCheckInResult(skipped=True, reason=reason, errors=tuple(errors))

	points_before = read_to_earn.extract_balance(me_body)
	promo = find_daily_checkin_promotion(me_body)
	if promo is None:
		logger.info("Daily Check-In promotion absent for %s; skipping.", account_label)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			skipped=True,
			reason="promotion_absent",
		)

	progress_before = parse_checkin_progress_from_promotions(me_body)
	if is_checked_in_today(promo, now=now):
		logger.info("Daily Check-In already completed today for %s (%s).", account_label, progress_before)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			checked_in=False,
			points_earned=0,
			completed=True,
			skipped=True,
			reason="already_completed",
		)

	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	offer_id = str(attrs.get("offerid") or DEFAULT_OFFER_ID).strip() or DEFAULT_OFFER_ID
	local_now = _local_now(now)
	payload = {
		"amount": 1,
		"country": target_country,
		"id": str(uuid.uuid4()),
		"type": DEFAULT_ACTIVITY_TYPE,
		"attributes": {
			"offerid": offer_id,
			"date": local_now.strftime("%Y%m%d"),
			"signIn": False,
			"timezoneOffset": _format_timezone_offset(local_now),
		},
	}
	extra_headers = {
		"x-rewards-appid": DEFAULT_APP_ID,
		"x-rewards-country": target_country,
	}

	resp, post_err = read_to_earn.request_with_retries(
		"POST",
		read_to_earn.DAPI_ACTIVITIES_URL,
		session=http_session,
		headers=read_to_earn.api_headers(
			current_token,
			include_content_type=True,
			extra_headers=extra_headers,
		),
		json_body=payload,
		max_retries=max_retries,
		sleep_fn=sleep_fn,
	)

	if resp is not None and resp.status_code == 401:
		refreshed, reauth_err = read_to_earn.reauthorize_token(
			session=http_session,
			driver=driver,
			account=account,
			token_data=token_data,
			sleep_fn=sleep_fn,
		)
		if refreshed and refreshed.get("access_token"):
			token_data = refreshed
			current_token = str(refreshed["access_token"])
			resp, post_err = read_to_earn.request_with_retries(
				"POST",
				read_to_earn.DAPI_ACTIVITIES_URL,
				session=http_session,
				headers=read_to_earn.api_headers(
					current_token,
					include_content_type=True,
					extra_headers=extra_headers,
				),
				json_body=payload,
				max_retries=max_retries,
				sleep_fn=sleep_fn,
			)
		elif reauth_err:
			post_err = reauth_err

	if resp is None:
		err_msg = post_err or "Network failure posting Daily Check-In activity"
		logger.warning("Daily Check-In failed for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			reason="network_error",
			errors=tuple(errors),
		)

	if resp.status_code == 401:
		err_msg = post_err or "HTTP 401 Unauthorized posting Daily Check-In activity"
		logger.warning("Daily Check-In unauthorized for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			reason="unauthorized",
			errors=tuple(errors),
		)

	if resp.status_code != 200:
		err_msg = post_err or f"HTTP {resp.status_code} posting Daily Check-In activity"
		logger.warning("Daily Check-In stopped for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			reason=f"http_{resp.status_code}",
			errors=tuple(errors),
		)

	try:
		post_body = resp.json()
	except ValueError:
		err_msg = "Non-JSON response from /dapi/me/activities"
		logger.warning("Daily Check-In stopped for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		return DailyCheckInResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			reason="invalid_response",
			errors=tuple(errors),
		)

	points_after = read_to_earn.extract_balance(post_body)
	if points_after is None:
		points_after = points_before

	awarded = read_to_earn.extract_activity_points(post_body)
	if awarded is None:
		if points_before is not None and points_after is not None and points_after > points_before:
			awarded = points_after - points_before
		else:
			awarded = 0

	checked_in = awarded > 0
	points_earned = max(0, awarded)
	if points_before is not None and points_after is not None and points_after > points_before:
		points_earned = max(points_earned, points_after - points_before)

	progress_after = progress_before
	final_complete = checked_in
	final_status, final_me, final_err = read_to_earn.fetch_me(
		http_session,
		current_token,
		max_retries=0,
		sleep_fn=sleep_fn,
	)
	if final_status == 200 and final_me is not None:
		final_bal = read_to_earn.extract_balance(final_me)
		if final_bal is not None:
			points_after = final_bal
		final_promo = find_daily_checkin_promotion(final_me)
		parsed_after = parse_checkin_progress_from_promotions(final_me)
		if parsed_after is not None:
			progress_after = parsed_after
		if final_promo is not None:
			final_complete = checked_in or is_checked_in_today(final_promo, now=now)
	elif final_err:
		logger.debug("Final /dapi/me check failed for %s: %s", account_label, final_err)

	reason = None if checked_in else "zero_award"
	return DailyCheckInResult(
		points_before=points_before,
		points_after=points_after,
		progress_before=progress_before,
		progress_after=progress_after,
		checked_in=checked_in,
		points_earned=points_earned,
		completed=final_complete,
		skipped=False,
		reason=reason,
		errors=tuple(errors),
	)


def run_daily_checkin(
	driver_or_session: Any,
	account: accounts.Account | None = None,
	**kwargs: Any,
) -> DailyCheckInResult:
	"""Execute mobile Daily Check-In safely; logs errors and never raises."""
	try:
		return _run_daily_checkin_impl(driver_or_session, account, **kwargs)
	except Exception as exc:
		account_label = getattr(account, "name", None) or "unknown"
		summary = f"Unexpected Daily Check-In error: {log_utils.exception_summary(exc)}"
		logger.error(
			"Daily Check-In failed for %s: %s",
			account_label,
			summary,
			exc_info=logger.isEnabledFor(logging.DEBUG),
		)
		return DailyCheckInResult(
			skipped=False,
			reason="unexpected_error",
			errors=(summary,),
		)
