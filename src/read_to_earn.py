"""Microsoft Rewards Read-to-Earn automation via mobile OAuth + dapi API."""

from dataclasses import dataclass
from pathlib import Path
import json
import logging
import os
import random
import re
import tempfile
import time
from typing import Any, Callable
import urllib.parse
import uuid

import requests
from selenium.webdriver.common.by import By

import accounts
from file_replace import replace_file
import log_utils

logger = logging.getLogger(__name__)

ENV_VAR = "READ_TO_EARN"
COUNTRY_ENV_VAR = "READ_TO_EARN_COUNTRY"

OAUTH_AUTHORIZE_URL = "https://login.live.com/oauth20_authorize.srf"
OAUTH_TOKEN_URL = "https://login.live.com/oauth20_token.srf"
DEFAULT_CLIENT_ID = "0000000040170455"
DEFAULT_REDIRECT_URI = "https://login.live.com/oauth20_desktop.srf"
DEFAULT_SCOPE = "service::prod.rewardsplatform.microsoft.com::MBI_SSL"

DAPI_ME_URL = "https://prod.rewardsplatform.microsoft.com/dapi/me"
DAPI_ACTIVITIES_URL = "https://prod.rewardsplatform.microsoft.com/dapi/me/activities"
DAPI_ME_PARAMS = {"channel": "SAAndroid", "options": "613"}

MOBILE_USER_AGENT = (
	"Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
	"(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 "
	"BingSapphire/34.5.441119006"
)

DEFAULT_APP_VERSION = "34.5.441119006"
DEFAULT_APP_ID = f"SAAndroid/{DEFAULT_APP_VERSION}"
DEFAULT_LANGUAGE = "en-US"

TOKEN_CACHE_FILENAME = ".r2e_oauth_token.json"
TOKEN_CACHE_DIR_ENV_VAR = "R2E_TOKEN_CACHE_DIR"
DEFAULT_COUNTRY = "vn"
DEFAULT_ACTIVITY_TYPE = 101
DEFAULT_DELAY_RANGE = (2.0, 6.0)
DEFAULT_MAX_RETRIES = 2
REQUEST_TIMEOUT_SECONDS = 20
OAUTH_REDIRECT_TIMEOUT_SECONDS = 25

READ_TO_EARN_LABELS = (
	"read to earn",
	"read articles",
	"read article",
	"đọc để kiếm",
	"doc de kiem",
	"đọc tin",
)

_BLOCKED_URL_MARKERS = ("/ppsecure/", "recover", "abuse", "proof", "interrupt")
_BLOCKED_TITLE_MARKERS = ("captcha", "verify")


@dataclass(frozen=True)
class ReadToEarnResult:
	"""Summary of a single Read-to-Earn run for one account."""

	points_before: int | None = None
	points_after: int | None = None
	progress_before: tuple[int, int] | None = None
	progress_after: tuple[int, int] | None = None
	articles_read: int = 0
	points_earned: int = 0
	completed: bool = False
	skipped: bool = False
	reason: str | None = None
	errors: tuple[str, ...] = ()


def is_read_to_earn_enabled() -> bool:
	"""Return whether READ_TO_EARN is enabled in the environment (default False)."""
	return os.environ.get(ENV_VAR, "").strip().lower() in ("1", "true", "yes")


def _default_country() -> str:
	return os.environ.get(COUNTRY_ENV_VAR, DEFAULT_COUNTRY).strip().lower() or DEFAULT_COUNTRY


def parse_int(value: Any) -> int | None:
	if value is None or isinstance(value, bool):
		return None
	try:
		return int(str(value).strip())
	except (TypeError, ValueError):
		return None


_parse_int = parse_int


def parse_progress_from_text(text: str) -> tuple[int, int] | None:
	"""Parse (earned, max_pts) for Read-to-Earn from UI text, or None if absent."""
	if not text:
		return None

	lines = [line.strip() for line in text.splitlines() if line.strip()]
	for i, line in enumerate(lines):
		line_lower = line.lower()
		if any(label in line_lower for label in READ_TO_EARN_LABELS):
			for candidate in lines[i:i + 4]:
				match = re.search(r"([\d,]+)\s*/\s*([\d,]+)", candidate)
				if match:
					earned = int(match.group(1).replace(",", ""))
					max_pts = int(match.group(2).replace(",", ""))
					return earned, max_pts

	return None


def extract_promotions_list(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]] | None:
	if isinstance(payload, list):
		return [item for item in payload if isinstance(item, dict)]
	if isinstance(payload, dict):
		response = payload.get("response")
		if isinstance(response, dict) and isinstance(response.get("promotions"), list):
			return [item for item in response["promotions"] if isinstance(item, dict)]
		if isinstance(payload.get("promotions"), list):
			return [item for item in payload["promotions"] if isinstance(item, dict)]
	return None


_extract_promotions_list = extract_promotions_list


def find_read_to_earn_promotion(payload: dict[str, Any] | list[dict[str, Any]]) -> dict[str, Any] | None:
	"""Locate the Read-to-Earn promotion object from a `/dapi/me` payload or list."""
	promotions = extract_promotions_list(payload)
	if not promotions:
		return None

	for promo in promotions:
		name = str(promo.get("name") or "").lower()
		attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
		offerid = str(attrs.get("offerid") or "").lower()
		promo_type = str(attrs.get("type") or "").lower()
		if promo_type == "msnreadearn" or "readarticle" in name or "readarticle" in offerid:
			return promo

	return None


def parse_progress_from_promotions(payload: dict[str, Any] | list[dict[str, Any]]) -> tuple[int, int] | None:
	"""Parse (earned_pts, max_pts) from a Rewards `/dapi/me` payload or promotions list."""
	promo = find_read_to_earn_promotion(payload)
	if not promo:
		return None

	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	candidates = (
		(attrs.get("pointprogress"), attrs.get("pointmax")),
		(attrs.get("progress"), attrs.get("max")),
		(promo.get("activityProgress"), promo.get("activityProgressMax")),
		(attrs.get("activityprogress"), attrs.get("activitymax")),
	)
	for raw_earned, raw_max in candidates:
		earned = _parse_int(raw_earned)
		max_pts = _parse_int(raw_max)
		if earned is not None and max_pts is not None:
			return earned, max_pts

	return None


def _parse_article_counts(promo: dict[str, Any]) -> tuple[int, int] | None:
	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	done = _parse_int(attrs.get("activityprogress"))
	total = _parse_int(attrs.get("activitymax"))
	if done is not None and total is not None and total > 0:
		return done, total
	return None


def _is_promotion_complete(promo: dict[str, Any], progress: tuple[int, int] | None) -> bool:
	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	if str(attrs.get("complete") or "").strip().lower() == "true":
		return True
	if progress is not None and progress[1] > 0 and progress[0] >= progress[1]:
		return True
	counts = _parse_article_counts(promo)
	if counts is not None and counts[0] >= counts[1]:
		return True
	return False


def extract_balance(me_payload: Any) -> int | None:
	if not isinstance(me_payload, dict):
		return None
	resp = me_payload.get("response")
	if isinstance(resp, dict):
		bal = parse_int(resp.get("balance"))
		if bal is not None:
			return bal
	return parse_int(me_payload.get("balance"))


_extract_balance = extract_balance


def api_headers(
	access_token: str,
	*,
	include_content_type: bool = False,
	country: str | None = None,
	language: str = DEFAULT_LANGUAGE,
	app_id: str = DEFAULT_APP_ID,
	is_mobile: bool = True,
	partner_id: str | None = None,
	flights: str | None = None,
	extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
	resolved_country = (country or _default_country()).strip().lower() or DEFAULT_COUNTRY
	headers = {
		"Authorization": f"Bearer {access_token}",
		"Accept": "application/json",
		"User-Agent": MOBILE_USER_AGENT,
		"X-Rewards-AppId": app_id,
		"X-Rewards-Country": resolved_country,
		"X-Rewards-Language": language,
		"X-Rewards-IsMobile": "true" if is_mobile else "false",
	}
	if partner_id:
		headers["X-Rewards-PartnerId"] = partner_id
	if flights:
		headers["X-Rewards-Flights"] = flights
	if include_content_type:
		headers["Content-Type"] = "application/json"
	if extra_headers:
		headers.update(extra_headers)
	return headers


_api_headers = api_headers


def read_progress(
	source: Any,
	*,
	access_token: str | None = None,
	country: str | None = None,
	language: str = DEFAULT_LANGUAGE,
) -> tuple[int, int] | None:
	"""Read current Read-to-Earn progress `(earned, max_pts)` from text, JSON, session, or driver."""
	if source is None:
		return None

	if isinstance(source, str):
		return parse_progress_from_text(source)

	if isinstance(source, (dict, list)):
		return parse_progress_from_promotions(source)

	if hasattr(source, "find_elements"):
		try:
			own_text = getattr(source, "text", "") or ""
			parsed = parse_progress_from_text(own_text)
			if parsed is not None:
				return parsed

			for body in source.find_elements(By.TAG_NAME, "body"):
				parsed = parse_progress_from_text(getattr(body, "text", "") or "")
				if parsed is not None:
					return parsed
		except Exception as exc:
			logger.debug("Failed reading Read-to-Earn progress from driver: %s", log_utils.exception_summary(exc))
		return None

	if hasattr(source, "get"):
		token = access_token or _token_from_session_headers(source)
		if not token:
			return None
		try:
			resp = source.get(
				DAPI_ME_URL,
				params=DAPI_ME_PARAMS,
				headers=api_headers(token, country=country, language=language),
				timeout=REQUEST_TIMEOUT_SECONDS,
			)
			if resp.status_code == 200:
				return parse_progress_from_promotions(resp.json())
		except Exception as exc:
			logger.debug("Failed reading Read-to-Earn progress from API session: %s", log_utils.exception_summary(exc))

	return None


def _token_from_session_headers(session: Any) -> str | None:
	headers = getattr(session, "headers", None)
	if not isinstance(headers, dict) and not hasattr(headers, "get"):
		return None
	auth = headers.get("Authorization") or headers.get("authorization") or ""
	if isinstance(auth, str) and auth.lower().startswith("bearer "):
		token = auth.split(" ", 1)[1].strip()
		return token or None
	return None


def _token_cache_path(account: accounts.Account | None) -> Path | None:
	if account is None:
		return None
	override = os.environ.get(TOKEN_CACHE_DIR_ENV_VAR, "").strip()
	if override:
		raw_name = getattr(account, "name", "") or "default"
		safe_name = raw_name if accounts.directory_name_is_valid(raw_name) else "default"
		root = os.path.realpath(override)
		target_dir = os.path.join(override, safe_name)
		resolved = os.path.realpath(target_dir)
		if os.path.commonpath([root, resolved]) != root:
			return None
		return Path(target_dir) / TOKEN_CACHE_FILENAME
	if not getattr(account, "user_data_dir", None):
		return None
	return Path(account.user_data_dir) / TOKEN_CACHE_FILENAME


def load_cached_token(account: accounts.Account | None) -> dict[str, Any] | None:
	"""Load cached OAuth token payload from the account's profile directory."""
	path = _token_cache_path(account)
	if path is None or not path.exists():
		return None
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else None
	except Exception as exc:
		logger.debug("Failed reading OAuth token cache: %s", log_utils.exception_summary(exc))
		return None


def save_cached_token(account: accounts.Account | None, token_data: dict[str, Any]) -> None:
	"""Persist OAuth token payload inside the gitignored account profile directory."""
	path = _token_cache_path(account)
	if path is None:
		return
	try:
		path.parent.mkdir(parents=True, exist_ok=True)
		payload = {
			"access_token": token_data.get("access_token"),
			"refresh_token": token_data.get("refresh_token"),
			"token_type": token_data.get("token_type"),
			"expires_in": token_data.get("expires_in"),
			"scope": token_data.get("scope"),
			"fetched_at": token_data.get("fetched_at", time.time()),
		}
		with tempfile.NamedTemporaryFile(
			mode="w",
			dir=path.parent,
			prefix=".r2e-token-",
			suffix=".tmp",
			delete=False,
			encoding="utf-8",
		) as handle:
			json.dump(payload, handle, indent=2)
			tmp_path = handle.name
		replace_file(tmp_path, path)
	except Exception as exc:
		logger.warning("Could not save OAuth token cache: %s", log_utils.exception_summary(exc))


def token_is_fresh(token_data: dict[str, Any], now: float | None = None) -> bool:
	if not token_data.get("access_token"):
		return False
	fetched_at = float(token_data.get("fetched_at") or token_data.get("_fetched_at") or 0.0)
	expires_in = parse_int(token_data.get("expires_in")) or 0
	current = time.time() if now is None else now
	return (current - fetched_at) < max(0, expires_in - 60)


_token_is_fresh = token_is_fresh


def refresh_oauth_token(
	session: Any,
	refresh_token: str,
	*,
	client_id: str = DEFAULT_CLIENT_ID,
	redirect_uri: str = DEFAULT_REDIRECT_URI,
	scope: str = DEFAULT_SCOPE,
) -> tuple[dict[str, Any] | None, str | None]:
	"""Exchange a refresh_token for a new access_token (with required scope)."""
	try:
		resp = session.post(
			OAUTH_TOKEN_URL,
			data={
				"client_id": client_id,
				"redirect_uri": redirect_uri,
				"grant_type": "refresh_token",
				"refresh_token": refresh_token,
				"scope": scope,
			},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
	except Exception as exc:
		return None, f"Refresh request failed: {log_utils.exception_summary(exc)}"

	try:
		data = resp.json()
	except ValueError:
		return None, f"Token refresh returned HTTP {resp.status_code} non-JSON response"

	if resp.status_code != 200 or not isinstance(data, dict) or not data.get("access_token"):
		err_code = data.get("error") if isinstance(data, dict) else "unknown"
		return None, f"Token refresh failed: HTTP {resp.status_code} ({err_code})"

	merged = dict(data)
	if not merged.get("refresh_token"):
		merged["refresh_token"] = refresh_token
	merged["fetched_at"] = time.time()
	return merged, None


def _safe_url_for_log(url: str) -> str:
	parts = urllib.parse.urlsplit(url or "")
	return f"{parts.scheme}://{parts.netloc}{parts.path}"


def obtain_oauth_code_via_driver(
	driver: Any,
	*,
	client_id: str = DEFAULT_CLIENT_ID,
	redirect_uri: str = DEFAULT_REDIRECT_URI,
	scope: str = DEFAULT_SCOPE,
	timeout_seconds: float = OAUTH_REDIRECT_TIMEOUT_SECONDS,
	sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str | None, str | None]:
	"""Use an active signed-in Edge WebDriver to obtain an OAuth authorization code."""
	auth_url = f"{OAUTH_AUTHORIZE_URL}?" + urllib.parse.urlencode({
		"client_id": client_id,
		"redirect_uri": redirect_uri,
		"response_type": "code",
		"scope": scope,
	})
	try:
		driver.get(auth_url)
	except Exception as exc:
		return None, f"OAuth authorize navigation failed: {log_utils.exception_summary(exc)}"

	deadline = time.monotonic() + max(0.0, timeout_seconds)
	while True:
		cur = getattr(driver, "current_url", "") or ""
		if cur.startswith(redirect_uri):
			qs = urllib.parse.parse_qs(urllib.parse.urlsplit(cur).query)
			if qs.get("code"):
				return qs["code"][0], None
			if qs.get("error"):
				return None, f"OAuth error: {qs['error'][0]}"
			return None, "OAuth redirect arrived without code or error"

		title = (getattr(driver, "title", "") or "").lower()
		page_hint = cur.lower()
		if any(marker in page_hint for marker in _BLOCKED_URL_MARKERS) or any(
			marker in title for marker in _BLOCKED_TITLE_MARKERS
		):
			return None, f"Interactive verification or sign-in required at {_safe_url_for_log(cur)}"

		if time.monotonic() >= deadline:
			return None, f"Timed out waiting for OAuth redirect (on {_safe_url_for_log(cur)})"
		sleep_fn(0.25)


def exchange_code_for_token(
	session: Any,
	code: str,
	*,
	client_id: str = DEFAULT_CLIENT_ID,
	redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> tuple[dict[str, Any] | None, str | None]:
	"""Exchange an OAuth authorization code for access and refresh tokens."""
	try:
		resp = session.post(
			OAUTH_TOKEN_URL,
			data={
				"client_id": client_id,
				"redirect_uri": redirect_uri,
				"grant_type": "authorization_code",
				"code": code,
			},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
	except Exception as exc:
		return None, f"Token exchange request failed: {log_utils.exception_summary(exc)}"

	try:
		data = resp.json()
	except ValueError:
		return None, f"Token exchange returned HTTP {resp.status_code} non-JSON response"

	if resp.status_code != 200 or not isinstance(data, dict) or not data.get("access_token"):
		err_code = data.get("error") if isinstance(data, dict) else "unknown"
		return None, f"Token exchange failed: HTTP {resp.status_code} ({err_code})"

	data = dict(data)
	data["fetched_at"] = time.time()
	return data, None


def has_usable_cached_token(account: accounts.Account | None) -> bool:
	"""Return True when the account has a non-expired token or a refresh token on disk."""
	cached = load_cached_token(account)
	if not cached:
		return False
	return _token_is_fresh(cached) or bool(cached.get("refresh_token"))


def resolve_initial_token(
	*,
	session: Any,
	driver: Any,
	account: accounts.Account | None,
	explicit_token: str | None,
	sleep_fn: Callable[[float], None],
) -> tuple[dict[str, Any] | None, str | None, str | None]:
	"""Return (token_data, error_message, reason_code)."""
	if explicit_token:
		cached = load_cached_token(account) or {}
		token_data = dict(cached)
		token_data["access_token"] = explicit_token
		return token_data, None, None

	header_token = _token_from_session_headers(session)
	if header_token:
		cached = load_cached_token(account) or {}
		token_data = dict(cached)
		token_data["access_token"] = header_token
		return token_data, None, None

	cached = load_cached_token(account)
	if cached:
		if _token_is_fresh(cached):
			return cached, None, None
		if cached.get("refresh_token"):
			refreshed, err = refresh_oauth_token(session, cached["refresh_token"])
			if refreshed:
				save_cached_token(account, refreshed)
				return refreshed, None, None
			logger.warning("Read-to-Earn cached token refresh failed (%s)", err)

	if driver is None:
		return None, "No valid cached OAuth token and no browser driver available", "no_auth_token"

	code, err = obtain_oauth_code_via_driver(driver, sleep_fn=sleep_fn)
	if err or not code:
		return None, err or "No OAuth authorization code returned", "auth_blocked"

	token_data, err = exchange_code_for_token(session, code)
	if err or not token_data:
		return None, err or "Token exchange failed", "auth_failed"

	save_cached_token(account, token_data)
	return token_data, None, None


_resolve_initial_token = resolve_initial_token


def reauthorize_token(
	*,
	session: Any,
	driver: Any,
	account: accounts.Account | None,
	token_data: dict[str, Any],
	sleep_fn: Callable[[float], None],
) -> tuple[dict[str, Any] | None, str | None]:
	"""Attempt refresh_token rotation first, falling back to driver OAuth code capture."""
	refresh_tok = token_data.get("refresh_token")
	if refresh_tok:
		refreshed, err = refresh_oauth_token(session, refresh_tok)
		if refreshed:
			save_cached_token(account, refreshed)
			return refreshed, None
		logger.warning("Read-to-Earn refresh after 401 failed (%s)", err)

	if driver is not None:
		code, err = obtain_oauth_code_via_driver(driver, sleep_fn=sleep_fn)
		if code and not err:
			exchanged, ex_err = exchange_code_for_token(session, code)
			if exchanged:
				save_cached_token(account, exchanged)
				return exchanged, None
			return None, ex_err
		return None, err

	return None, "HTTP 401 Unauthorized and token refresh unavailable"


_reauthorize_token = reauthorize_token


def request_with_retries(
	method: str,
	url: str,
	*,
	session: Any,
	headers: dict[str, str],
	params: dict[str, str] | None = None,
	json_body: dict[str, Any] | None = None,
	max_retries: int = DEFAULT_MAX_RETRIES,
	sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[Any | None, str | None]:
	"""Perform HTTP call with bounded retries on network errors, 429, or 5xx."""
	attempts = max(1, max_retries + 1)
	last_error = None
	for attempt in range(attempts):
		try:
			if method == "GET":
				resp = session.get(
					url,
					params=params,
					headers=headers,
					timeout=REQUEST_TIMEOUT_SECONDS,
				)
			else:
				resp = session.post(
					url,
					json=json_body,
					headers=headers,
					timeout=REQUEST_TIMEOUT_SECONDS,
				)
		except requests.RequestException as exc:
			last_error = f"Network error: {log_utils.exception_summary(exc)}"
			if attempt + 1 < attempts:
				sleep_fn(min(1.5 * (attempt + 1), 5.0))
				continue
			return None, last_error

		if resp.status_code == 429 or resp.status_code >= 500:
			last_error = f"HTTP {resp.status_code} from {urllib.parse.urlsplit(url).path}"
			if attempt + 1 < attempts:
				sleep_fn(min(1.5 * (attempt + 1), 5.0))
				continue
			return resp, last_error

		return resp, None

	return None, last_error or "Request failed"


_request_with_retries = request_with_retries


def fetch_me(
	session: Any,
	access_token: str,
	*,
	max_retries: int,
	sleep_fn: Callable[[float], None],
	country: str | None = None,
	language: str = DEFAULT_LANGUAGE,
	partner_id: str | None = None,
	flights: str | None = None,
	extra_headers: dict[str, str] | None = None,
	params: dict[str, str] | None = None,
) -> tuple[int | None, dict[str, Any] | None, str | None]:
	resp, err = request_with_retries(
		"GET",
		DAPI_ME_URL,
		session=session,
		headers=api_headers(
			access_token,
			country=country,
			language=language,
			partner_id=partner_id,
			flights=flights,
			extra_headers=extra_headers,
		),
		params=params if params is not None else DAPI_ME_PARAMS,
		max_retries=max_retries,
		sleep_fn=sleep_fn,
	)
	if resp is None:
		return None, None, err

	try:
		body = resp.json()
	except ValueError:
		body = None

	if resp.status_code == 401:
		return 401, body if isinstance(body, dict) else None, "HTTP 401 Unauthorized on /dapi/me"
	if resp.status_code != 200 or not isinstance(body, dict):
		return resp.status_code, body if isinstance(body, dict) else None, err or f"HTTP {resp.status_code} on /dapi/me"
	return 200, body, None


_fetch_me = fetch_me


def extract_activity_points(post_body: Any) -> int | None:
	if not isinstance(post_body, dict):
		return None
	resp_obj = post_body.get("response")
	activity = None
	if isinstance(resp_obj, dict) and isinstance(resp_obj.get("activity"), dict):
		activity = resp_obj["activity"]
	elif isinstance(post_body.get("activity"), dict):
		activity = post_body["activity"]
	if isinstance(activity, dict):
		attrs = activity.get("a")
		if isinstance(attrs, dict):
			give_points = parse_int(attrs.get("give_points"))
			if give_points is not None:
				if give_points > 0:
					return give_points
				p_val = parse_int(activity.get("p"))
				return p_val if p_val is not None and p_val > 0 else give_points
		return parse_int(activity.get("p"))
	return None


_extract_activity_points = extract_activity_points


def _run_read_to_earn_impl(
	driver_or_session: Any,
	account: accounts.Account | None = None,
	max_articles: int = 10,
	*,
	session: Any = None,
	access_token: str | None = None,
	country: str | None = None,
	delay_range: tuple[float, float] = DEFAULT_DELAY_RANGE,
	sleep_fn: Callable[[float], None] = time.sleep,
	max_retries: int = DEFAULT_MAX_RETRIES,
) -> ReadToEarnResult:
	if hasattr(driver_or_session, "get") and hasattr(driver_or_session, "post"):
		http_session = driver_or_session
		driver = None
	else:
		driver = driver_or_session
		http_session = session if session is not None else requests.Session()

	errors: list[str] = []
	target_country = (country or _default_country()).strip().lower() or DEFAULT_COUNTRY
	account_label = getattr(account, "name", None) or "unknown"

	token_data, auth_err, reason_code = _resolve_initial_token(
		session=http_session,
		driver=driver,
		account=account,
		explicit_token=access_token,
		sleep_fn=sleep_fn,
	)
	if not token_data or not token_data.get("access_token"):
		if auth_err:
			logger.warning("Read-to-Earn skipped for %s: %s", account_label, auth_err)
			errors.append(auth_err)
		return ReadToEarnResult(
			skipped=True,
			reason=reason_code or "no_auth_token",
			errors=tuple(errors),
		)

	current_token = str(token_data["access_token"])

	status_code, me_body, me_err = fetch_me(
		http_session,
		current_token,
		max_retries=max_retries,
		sleep_fn=sleep_fn,
		country=target_country,
	)
	if status_code == 401:
		refreshed, reauth_err = reauthorize_token(
			session=http_session,
			driver=driver,
			account=account,
			token_data=token_data,
			sleep_fn=sleep_fn,
		)
		if refreshed and refreshed.get("access_token"):
			token_data = refreshed
			current_token = str(refreshed["access_token"])
			status_code, me_body, me_err = fetch_me(
				http_session,
				current_token,
				max_retries=max_retries,
				sleep_fn=sleep_fn,
				country=target_country,
			)
		elif reauth_err:
			me_err = reauth_err

	if status_code != 200 or me_body is None:
		err_msg = me_err or f"Failed to query /dapi/me (status={status_code})"
		logger.warning("Read-to-Earn failed for %s: %s", account_label, err_msg)
		errors.append(err_msg)
		reason = "unauthorized" if status_code == 401 else "me_failed"
		return ReadToEarnResult(skipped=True, reason=reason, errors=tuple(errors))

	points_before = _extract_balance(me_body)
	promo = find_read_to_earn_promotion(me_body)
	if promo is None:
		logger.info("Read-to-Earn promotion absent for %s; skipping.", account_label)
		return ReadToEarnResult(
			points_before=points_before,
			points_after=points_before,
			skipped=True,
			reason="promotion_absent",
		)

	progress_before = parse_progress_from_promotions(me_body)
	if _is_promotion_complete(promo, progress_before):
		logger.info("Read-to-Earn already completed for %s (%s).", account_label, progress_before)
		return ReadToEarnResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			completed=True,
			skipped=True,
			reason="already_completed",
		)

	attrs = promo.get("attributes") if isinstance(promo.get("attributes"), dict) else {}
	offer_id = str(attrs.get("offerid") or promo.get("name") or "").strip()
	if not offer_id:
		err_msg = "Read-to-Earn promotion missing offerid"
		logger.warning("Read-to-Earn skipped for %s: %s", account_label, err_msg)
		return ReadToEarnResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			skipped=True,
			reason="missing_offerid",
			errors=(err_msg,),
		)

	counts = _parse_article_counts(promo)
	remaining_articles = (counts[1] - counts[0]) if counts is not None else max_articles
	target_articles = max(0, min(max_articles, remaining_articles))
	if target_articles == 0:
		return ReadToEarnResult(
			points_before=points_before,
			points_after=points_before,
			progress_before=progress_before,
			progress_after=progress_before,
			completed=True,
			skipped=True,
			reason="already_completed",
		)

	articles_read = 0
	points_earned = 0
	points_after = points_before
	delay_low, delay_high = delay_range
	stop_reason: str | None = None

	for idx in range(target_articles):
		if idx > 0 and delay_high > 0:
			wait_seconds = random.uniform(max(0.0, delay_low), max(delay_low, delay_high))
			if wait_seconds > 0:
				sleep_fn(wait_seconds)

		payload = {
			"amount": 1,
			"country": target_country,
			"id": str(uuid.uuid4()),
			"type": DEFAULT_ACTIVITY_TYPE,
			"attributes": {"offerid": offer_id},
		}

		resp, post_err = request_with_retries(
			"POST",
			DAPI_ACTIVITIES_URL,
			session=http_session,
			headers=api_headers(current_token, include_content_type=True, country=target_country),
			json_body=payload,
			max_retries=max_retries,
			sleep_fn=sleep_fn,
		)

		if resp is not None and resp.status_code == 401:
			refreshed, reauth_err = reauthorize_token(
				session=http_session,
				driver=driver,
				account=account,
				token_data=token_data,
				sleep_fn=sleep_fn,
			)
			if refreshed and refreshed.get("access_token"):
				token_data = refreshed
				current_token = str(refreshed["access_token"])
				resp, post_err = request_with_retries(
					"POST",
					DAPI_ACTIVITIES_URL,
					session=http_session,
					headers=api_headers(current_token, include_content_type=True, country=target_country),
					json_body=payload,
					max_retries=max_retries,
					sleep_fn=sleep_fn,
				)
			elif reauth_err:
				post_err = reauth_err

		if resp is None:
			err_msg = post_err or "Network failure posting Read-to-Earn activity"
			logger.warning("Read-to-Earn interrupted for %s at article %d: %s", account_label, idx + 1, err_msg)
			errors.append(err_msg)
			stop_reason = "network_error"
			break

		if resp.status_code == 401:
			err_msg = post_err or "HTTP 401 Unauthorized posting Read-to-Earn activity"
			logger.warning("Read-to-Earn unauthorized for %s: %s", account_label, err_msg)
			errors.append(err_msg)
			stop_reason = "unauthorized"
			break

		if resp.status_code != 200:
			err_msg = post_err or f"HTTP {resp.status_code} posting Read-to-Earn activity"
			logger.warning("Read-to-Earn stopped for %s: %s", account_label, err_msg)
			errors.append(err_msg)
			stop_reason = f"http_{resp.status_code}"
			break

		try:
			post_body = resp.json()
		except ValueError:
			err_msg = "Non-JSON response from /dapi/me/activities"
			logger.warning("Read-to-Earn stopped for %s: %s", account_label, err_msg)
			errors.append(err_msg)
			stop_reason = "invalid_response"
			break

		bal = _extract_balance(post_body)
		if bal is not None:
			points_after = bal

		awarded = _extract_activity_points(post_body)
		if awarded is None:
			awarded = 3
		if awarded <= 0:
			logger.info("Read-to-Earn stopped early for %s (activity awarded 0 points).", account_label)
			stop_reason = "zero_award"
			break

		articles_read += 1
		points_earned += awarded

	progress_after = progress_before
	final_complete = False
	final_status, final_me, final_err = fetch_me(
		http_session,
		current_token,
		max_retries=0,
		sleep_fn=sleep_fn,
		country=target_country,
	)
	if final_status == 200 and final_me is not None:
		final_bal = _extract_balance(final_me)
		if final_bal is not None:
			points_after = final_bal
		final_promo = find_read_to_earn_promotion(final_me)
		parsed_after = parse_progress_from_promotions(final_me)
		if parsed_after is not None:
			progress_after = parsed_after
		if final_promo is not None:
			final_complete = _is_promotion_complete(final_promo, progress_after)
	else:
		if final_err and not errors:
			logger.debug("Final /dapi/me check failed for %s: %s", account_label, final_err)
		if progress_before is not None and points_earned > 0:
			estimated = min(progress_before[1], progress_before[0] + points_earned)
			progress_after = (estimated, progress_before[1])
			final_complete = estimated >= progress_before[1]

	if points_before is not None and points_after is not None and points_after >= points_before:
		points_earned = max(points_earned, points_after - points_before)

	return ReadToEarnResult(
		points_before=points_before,
		points_after=points_after,
		progress_before=progress_before,
		progress_after=progress_after,
		articles_read=articles_read,
		points_earned=points_earned,
		completed=final_complete,
		skipped=False,
		reason=stop_reason,
		errors=tuple(errors),
	)


def run_read_to_earn(
	driver_or_session: Any,
	account: accounts.Account | None = None,
	max_articles: int = 10,
	**kwargs: Any,
) -> ReadToEarnResult:
	"""Execute Read-to-Earn safely; logs errors and never raises to the caller."""
	try:
		return _run_read_to_earn_impl(driver_or_session, account, max_articles=max_articles, **kwargs)
	except Exception as exc:
		account_label = getattr(account, "name", None) or "unknown"
		summary = f"Unexpected Read-to-Earn error: {log_utils.exception_summary(exc)}"
		logger.error(
			"Read-to-Earn failed for %s: %s",
			account_label,
			summary,
			exc_info=logger.isEnabledFor(logging.DEBUG),
		)
		return ReadToEarnResult(
			skipped=False,
			reason="unexpected_error",
			errors=(summary,),
		)
