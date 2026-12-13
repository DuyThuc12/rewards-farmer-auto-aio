"""Unit tests for Read-to-Earn feature flag, progress parsing, and OAuth API flow."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import requests
from selenium.webdriver.common.by import By

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(REPO_ROOT / "src"))

import accounts
from fakes import FakeDriver, FakeElement
import read_to_earn


class FakeResponse:
	def __init__(self, status_code=200, json_data=None, text=""):
		self.status_code = status_code
		self._json_data = json_data
		self.text = text

	def json(self):
		if isinstance(self._json_data, Exception):
			raise self._json_data
		if self._json_data is None:
			raise ValueError("No JSON body")
		return self._json_data


class FakeSession:
	def __init__(self, get_handler=None, post_handler=None, headers=None):
		self.get_handler = get_handler
		self.post_handler = post_handler
		self.headers = dict(headers or {})
		self.get_calls = []
		self.post_calls = []

	def get(self, url, params=None, headers=None, timeout=None):
		self.get_calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
		if self.get_handler is None:
			raise AssertionError(f"Unexpected GET {url}")
		return self.get_handler(url, params=params, headers=headers, timeout=timeout)

	def post(self, url, data=None, json=None, headers=None, timeout=None):
		self.post_calls.append({"url": url, "data": data, "json": json, "headers": headers, "timeout": timeout})
		if self.post_handler is None:
			raise AssertionError(f"Unexpected POST {url}")
		return self.post_handler(url, data=data, json=json, headers=headers, timeout=timeout)


class FakeOAuthDriver(FakeDriver):
	def __init__(self, redirect_url="", title=""):
		super().__init__()
		self.redirect_url = redirect_url
		self.current_url = "about:blank"
		self.title = title
		self.visited = []

	def get(self, url):
		self.visited.append(url)
		self.current_url = self.redirect_url


def make_me_payload(
	*,
	balance=150,
	pointprogress=0,
	pointmax=30,
	activityprogress=0,
	activitymax=10,
	complete=False,
	include_readarticle=True,
	offerid="ENUS_readarticle3_30points",
):
	promotions = [
		{
			"name": "other_promo",
			"attributes": {"offerid": "other_offer", "progress": "1", "max": "5"},
		}
	]
	if include_readarticle:
		promotions.append(
			{
				"name": f"{offerid}_Default",
				"priority": 1,
				"attributes": {
					"activitymax": str(activitymax),
					"activityprogress": str(activityprogress),
					"complete": "True" if complete else "False",
					"max": str(pointmax),
					"offerid": offerid,
					"pointmax": str(pointmax),
					"pointprogress": str(pointprogress),
					"progress": str(pointprogress),
					"type": "msnreadearn",
				},
			}
		)
	return {"response": {"balance": balance, "promotions": promotions}}


class ReadToEarnFlagTests(unittest.TestCase):
	def test_default_disabled_when_unset(self):
		with mock.patch.dict(os.environ, {}, clear=True):
			self.assertFalse(read_to_earn.is_read_to_earn_enabled())

	def test_disabled_values(self):
		for val in ("false", "0", "no", "", "off"):
			with self.subTest(val=val):
				with mock.patch.dict(os.environ, {"READ_TO_EARN": val}, clear=True):
					self.assertFalse(read_to_earn.is_read_to_earn_enabled())

	def test_enabled_values(self):
		for val in ("true", "TRUE", "1", "yes", " Yes "):
			with self.subTest(val=val):
				with mock.patch.dict(os.environ, {"READ_TO_EARN": val}, clear=True):
					self.assertTrue(read_to_earn.is_read_to_earn_enabled())


class ReadToEarnResultTests(unittest.TestCase):
	def test_result_defaults(self):
		result = read_to_earn.ReadToEarnResult()
		self.assertIsNone(result.points_before)
		self.assertIsNone(result.points_after)
		self.assertIsNone(result.progress_before)
		self.assertIsNone(result.progress_after)
		self.assertEqual(result.articles_read, 0)
		self.assertEqual(result.points_earned, 0)
		self.assertFalse(result.completed)
		self.assertFalse(result.skipped)
		self.assertIsNone(result.reason)
		self.assertEqual(result.errors, ())


class ReadProgressTests(unittest.TestCase):
	def test_read_progress_from_fake_driver_body(self):
		body = FakeElement(text="Rewards\nRead to earn\n12 / 30\nDone")
		driver = FakeDriver(children={(By.TAG_NAME, "body"): [body]})
		self.assertEqual(read_to_earn.read_progress(driver), (12, 30))

	def test_read_progress_from_vietnamese_label(self):
		body = FakeElement(text="Đọc để kiếm\n30/30")
		driver = FakeDriver(children={(By.TAG_NAME, "body"): [body]})
		self.assertEqual(read_to_earn.read_progress(driver), (30, 30))

	def test_read_progress_ignores_unrelated_counters(self):
		body = FakeElement(text="PC search\n90 / 90\nMobile search\n60 / 60")
		driver = FakeDriver(children={(By.TAG_NAME, "body"): [body]})
		self.assertIsNone(read_to_earn.read_progress(driver))

	def test_read_progress_from_live_string_attributes(self):
		payload = make_me_payload(pointprogress=18, pointmax=30, activityprogress=6, activitymax=10)
		self.assertEqual(read_to_earn.read_progress(payload), (18, 30))

	def test_read_progress_from_camel_case_fallback(self):
		payload = {
			"response": {
				"promotions": [
					{
						"name": "vn_readarticle3_30points",
						"activityProgress": 9,
						"activityProgressMax": 30,
						"attributes": {"offerid": "ENUS_readarticle3_30points"},
					}
				]
			}
		}
		self.assertEqual(read_to_earn.read_progress(payload), (9, 30))

	def test_read_progress_returns_none_when_promotion_absent(self):
		payload = make_me_payload(include_readarticle=False)
		self.assertIsNone(read_to_earn.read_progress(payload))

	def test_read_progress_from_session(self):
		payload = make_me_payload(pointprogress=24, pointmax=30, activityprogress=8, activitymax=10)
		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, payload),
			headers={"Authorization": "Bearer fake-token"},
		)
		self.assertEqual(read_to_earn.read_progress(session), (24, 30))
		self.assertEqual(session.get_calls[0]["params"], {"channel": "SAAndroid", "options": "613"})


class RunReadToEarnTests(unittest.TestCase):
	def setUp(self):
		self.temp_dir = self.enterContext(tempfile.TemporaryDirectory())
		self.account = accounts.Account(
			name="r2e-test",
			user_data_dir=os.path.join(self.temp_dir, "r2e-test"),
			profile_name="Default",
		)

	def test_already_at_cap_30_of_30_skips_without_posting(self):
		me_payload = make_me_payload(balance=180, pointprogress=30, pointmax=30, activityprogress=10, activitymax=10, complete=True)
		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, me_payload),
		)

		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			access_token="tok-123",
			delay_range=(0.0, 0.0),
		)

		self.assertEqual(len(session.post_calls), 0)
		self.assertEqual(result.points_before, 180)
		self.assertEqual(result.points_after, 180)
		self.assertEqual(result.progress_before, (30, 30))
		self.assertEqual(result.progress_after, (30, 30))
		self.assertEqual(result.articles_read, 0)
		self.assertTrue(result.completed)
		self.assertTrue(result.skipped)
		self.assertEqual(result.reason, "already_completed")
		self.assertEqual(result.errors, ())

	def test_promotion_absent_skips_cleanly(self):
		me_payload = make_me_payload(balance=150, include_readarticle=False)
		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, me_payload),
		)

		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			access_token="tok-123",
			delay_range=(0.0, 0.0),
		)

		self.assertEqual(len(session.post_calls), 0)
		self.assertEqual(result.points_before, 150)
		self.assertEqual(result.points_after, 150)
		self.assertIsNone(result.progress_before)
		self.assertFalse(result.completed)
		self.assertTrue(result.skipped)
		self.assertEqual(result.reason, "promotion_absent")
		self.assertEqual(result.errors, ())

	def test_runs_remaining_articles_stops_early_at_cap_with_delays(self):
		state = {"balance": 171, "articles": 7}

		def handle_get(url, **kw):
			pts = state["articles"] * 3
			return FakeResponse(
				200,
				make_me_payload(
					balance=state["balance"],
					pointprogress=pts,
					pointmax=30,
					activityprogress=state["articles"],
					activitymax=10,
					complete=state["articles"] >= 10,
				),
			)

		def handle_post(url, json=None, **kw):
			state["articles"] += 1
			state["balance"] += 3
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 3}}})

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		sleeps = []

		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			max_articles=10,
			access_token="tok-123",
			delay_range=(2.0, 4.0),
			sleep_fn=sleeps.append,
		)

		self.assertEqual(len(session.post_calls), 3)
		self.assertEqual(len(sleeps), 2)
		self.assertTrue(all(2.0 <= s <= 4.0 for s in sleeps))
		ids = {call["json"]["id"] for call in session.post_calls}
		self.assertEqual(len(ids), 3)
		self.assertEqual(session.post_calls[0]["json"]["type"], 101)
		self.assertEqual(session.post_calls[0]["json"]["country"], "vn")
		self.assertEqual(session.post_calls[0]["json"]["attributes"]["offerid"], "ENUS_readarticle3_30points")
		get_headers = session.get_calls[0]["headers"]
		post_headers = session.post_calls[0]["headers"]
		for hdrs in (get_headers, post_headers):
			self.assertEqual(hdrs["X-Rewards-AppId"], "SAAndroid/34.5.441119006")
			self.assertEqual(hdrs["X-Rewards-Country"], "vn")
			self.assertEqual(hdrs["X-Rewards-Language"], "en-US")
			self.assertEqual(hdrs["X-Rewards-IsMobile"], "true")
			self.assertIn("BingSapphire/34.5.441119006", hdrs["User-Agent"])
		self.assertEqual(read_to_earn.extract_activity_points({"response": {"activity": {"p": 0, "a": {"give_points": 5}}}}), 5)
		self.assertEqual(result.points_before, 171)
		self.assertEqual(result.points_after, 180)
		self.assertEqual(result.progress_before, (21, 30))
		self.assertEqual(result.progress_after, (30, 30))
		self.assertEqual(result.articles_read, 3)
		self.assertEqual(result.points_earned, 9)
		self.assertTrue(result.completed)
		self.assertFalse(result.skipped)
		self.assertEqual(result.errors, ())

	def test_401_without_refresh_returns_clean_error(self):
		session = FakeSession(get_handler=lambda url, **kw: FakeResponse(401, text=""))

		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			access_token="expired-token",
			delay_range=(0.0, 0.0),
		)

		self.assertTrue(result.skipped)
		self.assertEqual(result.reason, "unauthorized")
		self.assertEqual(result.articles_read, 0)
		self.assertTrue(any("401" in err for err in result.errors))

	def test_401_triggers_refresh_with_scope_and_persists_rotated_refresh_token(self):
		read_to_earn.save_cached_token(
			self.account,
			{
				"access_token": "stale-access",
				"refresh_token": "refresh-v1",
				"expires_in": 86400,
				"fetched_at": 9999999999.0,
			},
		)

		state = {"balance": 150, "articles": 9}

		def handle_get(url, headers=None, **kw):
			if headers and headers.get("Authorization") == "Bearer stale-access":
				return FakeResponse(401, text="")
			return FakeResponse(
				200,
				make_me_payload(
					balance=state["balance"],
					pointprogress=state["articles"] * 3,
					pointmax=30,
					activityprogress=state["articles"],
					activitymax=10,
					complete=state["articles"] >= 10,
				),
			)

		def handle_post(url, data=None, json=None, headers=None, **kw):
			if url == read_to_earn.OAUTH_TOKEN_URL:
				self.assertEqual(data["grant_type"], "refresh_token")
				self.assertEqual(data["refresh_token"], "refresh-v1")
				self.assertEqual(data["scope"], read_to_earn.DEFAULT_SCOPE)
				return FakeResponse(
					200,
					{
						"access_token": "fresh-access",
						"refresh_token": "refresh-v2-rotated",
						"expires_in": 86400,
						"token_type": "bearer",
						"scope": read_to_earn.DEFAULT_SCOPE,
					},
				)
			self.assertEqual(headers["Authorization"], "Bearer fresh-access")
			state["articles"] += 1
			state["balance"] += 3
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 3}}})

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		result = read_to_earn.run_read_to_earn(session, self.account, delay_range=(0.0, 0.0), sleep_fn=lambda _: None)

		self.assertEqual(result.articles_read, 1)
		self.assertEqual(result.points_earned, 3)
		self.assertTrue(result.completed)
		cached = read_to_earn.load_cached_token(self.account)
		self.assertEqual(cached["access_token"], "fresh-access")
		self.assertEqual(cached["refresh_token"], "refresh-v2-rotated")

	def test_mid_run_network_error_preserves_partial_progress_and_never_raises(self):
		state = {"balance": 150, "articles": 0, "post_calls": 0}

		def handle_get(url, **kw):
			if state["post_calls"] > 2:
				raise requests.ConnectionError("dns down")
			return FakeResponse(
				200,
				make_me_payload(
					balance=state["balance"],
					pointprogress=state["articles"] * 3,
					pointmax=30,
					activityprogress=state["articles"],
					activitymax=10,
				),
			)

		def handle_post(url, **kw):
			state["post_calls"] += 1
			if state["post_calls"] <= 2:
				state["articles"] += 1
				state["balance"] += 3
				return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 3}}})
			raise requests.ConnectionError("connection reset mid-run")

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			max_articles=5,
			access_token="tok-123",
			delay_range=(0.0, 0.0),
			sleep_fn=lambda _: None,
			max_retries=1,
		)

		self.assertEqual(result.points_before, 150)
		self.assertEqual(result.points_after, 156)
		self.assertEqual(result.articles_read, 2)
		self.assertEqual(result.points_earned, 6)
		self.assertEqual(result.progress_after, (6, 30))
		self.assertFalse(result.completed)
		self.assertEqual(result.reason, "network_error")
		self.assertTrue(any("Network error" in err for err in result.errors))

	def test_transient_post_error_retries_and_recovers(self):
		state = {"balance": 177, "articles": 9, "post_attempts": 0}

		def handle_get(url, **kw):
			return FakeResponse(
				200,
				make_me_payload(
					balance=state["balance"],
					pointprogress=state["articles"] * 3,
					pointmax=30,
					activityprogress=state["articles"],
					activitymax=10,
					complete=state["articles"] >= 10,
				),
			)

		def handle_post(url, **kw):
			state["post_attempts"] += 1
			if state["post_attempts"] == 1:
				raise requests.Timeout("timed out once")
			state["articles"] += 1
			state["balance"] += 3
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 3}}})

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		result = read_to_earn.run_read_to_earn(
			session,
			self.account,
			access_token="tok-123",
			delay_range=(0.0, 0.0),
			sleep_fn=lambda _: None,
			max_retries=1,
		)

		self.assertEqual(state["post_attempts"], 2)
		self.assertEqual(result.articles_read, 1)
		self.assertEqual(result.points_earned, 3)
		self.assertTrue(result.completed)
		self.assertEqual(result.errors, ())

	def test_unexpected_exception_never_raises(self):
		with mock.patch.object(read_to_earn, "_run_read_to_earn_impl", side_effect=RuntimeError("boom")):
			result = read_to_earn.run_read_to_earn(None, self.account)

		self.assertEqual(result.reason, "unexpected_error")
		self.assertTrue(any("boom" in err for err in result.errors))

	def test_driver_oauth_capture_and_blocked_detection(self):
		blocked_driver = FakeOAuthDriver(
			redirect_url="https://login.live.com/ppsecure/post.srf?secret=abc",
			title="Verify your account",
		)
		session = FakeSession()
		blocked_res = read_to_earn.run_read_to_earn(
			blocked_driver,
			self.account,
			session=session,
			delay_range=(0.0, 0.0),
			sleep_fn=lambda _: None,
		)
		self.assertTrue(blocked_res.skipped)
		self.assertEqual(blocked_res.reason, "auth_blocked")
		self.assertNotIn("secret=abc", " ".join(blocked_res.errors))

		ok_driver = FakeOAuthDriver(
			redirect_url=f"{read_to_earn.DEFAULT_REDIRECT_URI}?code=auth-code-secret",
		)
		state = {"balance": 177, "articles": 9}

		def handle_get(url, **kw):
			return FakeResponse(
				200,
				make_me_payload(
					balance=state["balance"],
					pointprogress=state["articles"] * 3,
					pointmax=30,
					activityprogress=state["articles"],
					activitymax=10,
					complete=state["articles"] >= 10,
				),
			)

		def handle_post(url, data=None, json=None, **kw):
			if url == read_to_earn.OAUTH_TOKEN_URL:
				self.assertEqual(data["grant_type"], "authorization_code")
				self.assertEqual(data["code"], "auth-code-secret")
				return FakeResponse(
					200,
					{
						"access_token": "tok-from-code",
						"refresh_token": "ref-from-code",
						"expires_in": 86400,
						"token_type": "bearer",
					},
				)
			state["articles"] += 1
			state["balance"] += 3
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 3}}})

		ok_session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		ok_res = read_to_earn.run_read_to_earn(
			ok_driver,
			self.account,
			session=ok_session,
			delay_range=(0.0, 0.0),
			sleep_fn=lambda _: None,
		)
		self.assertTrue(ok_res.completed)
		self.assertEqual(ok_res.articles_read, 1)
		self.assertEqual(read_to_earn.load_cached_token(self.account)["access_token"], "tok-from-code")

	def test_token_cache_dir_override_keeps_profile_dir_clean(self):
		external_dir = os.path.join(self.temp_dir, "external-data-dir")
		cache_root = os.path.join(self.temp_dir, "r2e-tokens")
		os.makedirs(external_dir, exist_ok=True)
		account = accounts.Account(name="main", user_data_dir=external_dir, profile_name="Default")

		with mock.patch.dict(os.environ, {read_to_earn.TOKEN_CACHE_DIR_ENV_VAR: cache_root}):
			read_to_earn.save_cached_token(
				account,
				{
					"access_token": "tok-override",
					"refresh_token": "ref-override",
					"expires_in": 86400,
					"fetched_at": 9999999999.0,
				},
			)
			self.assertTrue(read_to_earn.has_usable_cached_token(account))
			loaded = read_to_earn.load_cached_token(account)

		self.assertIsNotNone(loaded)
		self.assertEqual(loaded["access_token"], "tok-override")
		expected_cache = os.path.join(cache_root, "main", read_to_earn.TOKEN_CACHE_FILENAME)
		self.assertTrue(os.path.exists(expected_cache))
		self.assertFalse(os.path.exists(os.path.join(external_dir, read_to_earn.TOKEN_CACHE_FILENAME)))


if __name__ == "__main__":
	unittest.main()
