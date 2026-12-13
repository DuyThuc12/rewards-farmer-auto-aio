"""Unit tests for mobile Daily Check-In ("điểm danh") feature flag, parsing, and OAuth API flow."""

from datetime import datetime, timedelta, timezone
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
import daily_checkin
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


def make_checkin_me_payload(
	*,
	balance=180,
	progress=0,
	max_val=11760,
	last_updated="0001-01-01T00:00:00.0000000+00:00",
	complete=False,
	include_checkin=True,
	offerid="Gamification_Sapphire_DailyCheckIn",
):
	promotions = [
		{
			"name": "Gamification_Streak_Counter_Promotion",
			"attributes": {
				"activity_progress": "0",
				"last_updated": "0001-01-01T00:00:00.0000000+00:00",
				"offerid": "Gamification_Streak_Counter",
				"title": "Current day streak",
				"type": "streak",
			},
		}
	]
	if include_checkin:
		promotions.append(
			{
				"name": "Gamification_Sapphire_DailyCheckIn_Promotion",
				"priority": 5,
				"attributes": {
					"day_1_points": "5",
					"day_2_points": "5",
					"day_3_points": "10",
					"day_4_points": "10",
					"day_5_points": "15",
					"day_6_points": "15",
					"hidden": "True",
					"last_updated": last_updated,
					"offerid": offerid,
					"progress": str(progress),
					"title": "Daily check-in",
					"type": "checkin",
					"give_eligible": "True",
					"max": str(max_val),
					"complete": "True" if complete else "False",
				},
			}
		)
	return {"response": {"balance": balance, "promotions": promotions}}


def make_bingflyout_promo(
	*,
	completed=False,
	current_step=0,
	total_steps=7,
	streak_enabled=True,
	title_arg0=None,
	title_arg1=None,
):
	attrs = {
		"offerid": "DailyCheckIn_Parent_PuzzleOffer",
		"type": "daily_checkin",
		"progress": "0",
		"max": "1000",
		"point_max": "1000",
		"activityProgress": "1",
		"activity_max": "12",
		"isNewDashFlight": "True",
		"partner_sapphire_streakEnabled": "True" if streak_enabled else "False",
		"partner_sapphire_completed": "True" if completed else "False",
		"partner_sapphire_currentStep": str(current_step),
		"partner_sapphire_totalSteps": str(total_steps),
		"partner_sapphire_points": "[5,5,10,10,15,15,50]",
		"partner_sapphire_title": "DailyCheckIn_Sapphire_Title",
	}
	if title_arg0 is not None:
		attrs["partner_sapphire_titleArg0"] = str(title_arg0)
	if title_arg1 is not None:
		attrs["partner_sapphire_titleArg1"] = str(title_arg1)
	return {
		"name": "BingFlyout_Layout_DailyCheckIn",
		"priority": 1,
		"attributes": attrs,
	}


class DailyCheckInFlagTests(unittest.TestCase):
	def test_default_disabled_when_unset(self):
		with mock.patch.dict(os.environ, {}, clear=True):
			self.assertFalse(daily_checkin.is_daily_checkin_enabled())

	def test_disabled_values(self):
		for val in ("false", "0", "no", "", "off"):
			with self.subTest(val=val):
				with mock.patch.dict(os.environ, {"DAILY_CHECKIN": val}, clear=True):
					self.assertFalse(daily_checkin.is_daily_checkin_enabled())

	def test_enabled_values(self):
		for val in ("true", "TRUE", "1", "yes", " Yes "):
			with self.subTest(val=val):
				with mock.patch.dict(os.environ, {"DAILY_CHECKIN": val}, clear=True):
					self.assertTrue(daily_checkin.is_daily_checkin_enabled())


class DailyCheckInResultTests(unittest.TestCase):
	def test_result_defaults(self):
		res = daily_checkin.DailyCheckInResult()
		self.assertIsNone(res.points_before)
		self.assertIsNone(res.points_after)
		self.assertIsNone(res.progress_before)
		self.assertIsNone(res.progress_after)
		self.assertFalse(res.checked_in)
		self.assertEqual(res.points_earned, 0)
		self.assertFalse(res.completed)
		self.assertFalse(res.skipped)
		self.assertIsNone(res.reason)
		self.assertEqual(res.errors, ())


class DailyCheckInProgressTests(unittest.TestCase):
	def test_finds_checkin_promotion_and_ignores_streak_counter(self):
		payload = make_checkin_me_payload(progress=1, max_val=11760)
		promo = daily_checkin.find_daily_checkin_promotion(payload)
		self.assertIsNotNone(promo)
		self.assertEqual(promo["attributes"]["offerid"], "Gamification_Sapphire_DailyCheckIn")
		self.assertEqual(daily_checkin.read_checkin_progress(payload), (1, 11760))

	def test_returns_none_when_checkin_absent(self):
		payload = make_checkin_me_payload(include_checkin=False)
		self.assertIsNone(daily_checkin.find_daily_checkin_promotion(payload))
		self.assertIsNone(daily_checkin.read_checkin_progress(payload))

	def test_reads_progress_from_fake_driver_body(self):
		body = FakeElement(text="Rewards\nBing App Streak\nCheck-in: 0 / 1\n+5")
		driver = FakeDriver(children={(By.TAG_NAME, "body"): [body]})
		self.assertEqual(daily_checkin.read_checkin_progress(driver), (0, 1))

		vi_body = FakeElement(text="Điểm danh\n1/1")
		vi_driver = FakeDriver(children={(By.TAG_NAME, "body"): [vi_body]})
		self.assertEqual(daily_checkin.read_checkin_progress(vi_driver), (1, 1))

	def test_reads_progress_from_session(self):
		payload = make_checkin_me_payload(progress=2, max_val=11760)
		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, payload),
			headers={"Authorization": "Bearer tok"},
		)
		self.assertEqual(daily_checkin.read_checkin_progress(session), (2, 11760))


class RunDailyCheckInTests(unittest.TestCase):
	def setUp(self):
		self.temp_dir = self.enterContext(tempfile.TemporaryDirectory())
		self.account = accounts.Account(
			name="r2e-test",
			user_data_dir=os.path.join(self.temp_dir, "r2e-test"),
			profile_name="Default",
		)
		self.vn_tz = timezone(timedelta(hours=7))
		self.local_now = datetime(2026, 12, 10, 12, 15, 0, tzinfo=self.vn_tz)

	def test_first_time_checkin_posts_type_103_and_credits_points(self):
		state = {
			"balance": 180,
			"progress": 0,
			"last_updated": "0001-01-01T00:00:00.0000000+00:00",
		}

		def handle_get(url, **kw):
			return FakeResponse(
				200,
				make_checkin_me_payload(
					balance=state["balance"],
					progress=state["progress"],
					last_updated=state["last_updated"],
				),
			)

		def handle_post(url, json=None, headers=None, **kw):
			state["balance"] += 5
			state["progress"] = 1
			state["last_updated"] = "2026-12-10T05:15:00.1234567+00:00"
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 5}}})

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		res = daily_checkin.run_daily_checkin(
			session,
			self.account,
			access_token="tok-123",
			now=self.local_now,
		)

		self.assertEqual(len(session.post_calls), 1)
		call = session.post_calls[0]
		self.assertEqual(call["url"], read_to_earn.DAPI_ACTIVITIES_URL)
		self.assertEqual(call["json"]["type"], 103)
		self.assertEqual(call["json"]["amount"], 1)
		self.assertEqual(call["json"]["country"], "vn")
		self.assertEqual(call["json"]["channel"], "SAAndroid")
		self.assertEqual(call["json"]["attributes"], {})
		self.assertEqual(call["json"]["risk_context"], {})
		self.assertEqual(call["headers"]["X-Rewards-AppId"], daily_checkin.DEFAULT_APP_ID)
		self.assertEqual(call["headers"]["X-Rewards-Country"], "vn")
		self.assertEqual(call["headers"]["X-Rewards-Language"], "en-US")
		self.assertEqual(call["headers"]["X-Rewards-IsMobile"], "true")
		self.assertEqual(call["headers"]["X-Rewards-PartnerId"], "startapp")
		self.assertEqual(call["headers"]["X-Rewards-Flights"], "rwgobig")
		get_headers = session.get_calls[0]["headers"]
		self.assertEqual(get_headers["X-Rewards-AppId"], daily_checkin.DEFAULT_APP_ID)
		self.assertEqual(get_headers["X-Rewards-Country"], "vn")
		self.assertEqual(get_headers["X-Rewards-Language"], "en-US")
		self.assertEqual(get_headers["X-Rewards-IsMobile"], "true")
		self.assertEqual(get_headers["X-Rewards-PartnerId"], "startapp")
		self.assertEqual(get_headers["X-Rewards-Flights"], "rwgobig")

		self.assertTrue(res.checked_in)
		self.assertTrue(res.completed)
		self.assertFalse(res.skipped)
		self.assertEqual(res.points_before, 180)
		self.assertEqual(res.points_after, 185)
		self.assertEqual(res.points_earned, 5)
		self.assertEqual(res.progress_before, (0, 11760))
		self.assertEqual(res.progress_after, (1, 11760))
		self.assertEqual(res.errors, ())

	def test_already_checked_in_today_skips_post_even_when_complete_is_false(self):
		# 2026-12-09T20:00:00Z is 2026-12-10 03:00:00+07:00 (same local VN day).
		payload = make_checkin_me_payload(
			balance=185,
			progress=1,
			last_updated="2026-12-09T20:00:00.0000000+00:00",
			complete=False,
		)
		session = FakeSession(get_handler=lambda url, **kw: FakeResponse(200, payload))

		res = daily_checkin.run_daily_checkin(
			session,
			self.account,
			access_token="tok-123",
			now=self.local_now,
		)

		self.assertEqual(len(session.post_calls), 0)
		self.assertFalse(res.checked_in)
		self.assertTrue(res.completed)
		self.assertTrue(res.skipped)
		self.assertEqual(res.reason, "already_completed")
		self.assertEqual(res.points_before, 185)
		self.assertEqual(res.points_after, 185)
		self.assertEqual(res.progress_before, (1, 11760))
		self.assertEqual(res.progress_after, (1, 11760))
		self.assertEqual(res.errors, ())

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
		state = {"balance": 180, "progress": 0, "last_updated": "0001-01-01T00:00:00.0000000+00:00"}

		def handle_get(url, headers=None, **kw):
			if headers and headers.get("Authorization") == "Bearer stale-access":
				return FakeResponse(401, text="")
			return FakeResponse(
				200,
				make_checkin_me_payload(
					balance=state["balance"],
					progress=state["progress"],
					last_updated=state["last_updated"],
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
			state["balance"] += 5
			state["progress"] = 1
			state["last_updated"] = "2026-12-10T05:15:00.0000000+00:00"
			return FakeResponse(200, {"response": {"balance": state["balance"], "activity": {"p": 5}}})

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		res = daily_checkin.run_daily_checkin(session, self.account, now=self.local_now, sleep_fn=lambda _: None)

		self.assertTrue(res.checked_in)
		self.assertEqual(res.points_earned, 5)
		cached = read_to_earn.load_cached_token(self.account)
		self.assertEqual(cached["access_token"], "fresh-access")
		self.assertEqual(cached["refresh_token"], "refresh-v2-rotated")

	def test_promotion_absent_skips_cleanly(self):
		payload = make_checkin_me_payload(balance=180, include_checkin=False)
		session = FakeSession(get_handler=lambda url, **kw: FakeResponse(200, payload))

		res = daily_checkin.run_daily_checkin(session, self.account, access_token="tok-123", now=self.local_now)
		self.assertEqual(len(session.post_calls), 0)
		self.assertTrue(res.skipped)
		self.assertEqual(res.reason, "promotion_absent")
		self.assertEqual(res.points_before, 180)
		self.assertEqual(res.errors, ())

	def test_network_error_and_unexpected_exception_never_raise(self):
		me_payload = make_checkin_me_payload(balance=180, progress=0)

		def failing_post(url, **kw):
			raise requests.ConnectionError("connection dropped")

		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, me_payload),
			post_handler=failing_post,
		)
		res = daily_checkin.run_daily_checkin(
			session,
			self.account,
			access_token="tok-123",
			now=self.local_now,
			sleep_fn=lambda _: None,
			max_retries=1,
		)
		self.assertFalse(res.checked_in)
		self.assertEqual(res.reason, "network_error")
		self.assertTrue(any("Network error" in err for err in res.errors))

		with mock.patch.object(daily_checkin, "_run_daily_checkin_impl", side_effect=RuntimeError("kaboom")):
			unexpected = daily_checkin.run_daily_checkin(None, self.account)
		self.assertEqual(unexpected.reason, "unexpected_error")
		self.assertTrue(any("kaboom" in err for err in unexpected.errors))

	def test_bingflyout_does_not_hijack_offerid_and_skips_when_title_args_complete(self):
		payload = make_checkin_me_payload(balance=185, progress=1, last_updated="0001-01-01T00:00:00.0000000+00:00")
		# Put BingFlyout BEFORE Gamification_Sapphire_DailyCheckIn_Promotion.
		payload["response"]["promotions"].insert(
			0,
			make_bingflyout_promo(completed=True, current_step=1, total_steps=7, title_arg0=1, title_arg1=1),
		)

		sapphire = daily_checkin.find_daily_checkin_promotion(payload)
		self.assertIsNotNone(sapphire)
		self.assertEqual(sapphire["attributes"]["offerid"], "Gamification_Sapphire_DailyCheckIn")
		self.assertEqual(daily_checkin.parse_checkin_progress_from_promotions(payload), (1, 7))

		session = FakeSession(get_handler=lambda url, **kw: FakeResponse(200, payload))
		res = daily_checkin.run_daily_checkin(session, self.account, access_token="tok-123", now=self.local_now)
		self.assertEqual(len(session.post_calls), 0)
		self.assertTrue(res.completed)
		self.assertTrue(res.skipped)
		self.assertEqual(res.reason, "already_completed")
		self.assertEqual(res.progress_before, (1, 7))
		self.assertEqual(res.progress_after, (1, 7))

	def test_v2_posts_type_103_even_when_legacy_completed_true_if_title_arg0_is_zero(self):
		state = {
			"balance": 220,
			"step": 2,
			"arg0": 0,
			"completed": True,
			"last_updated": "2026-12-10T05:00:00.0000000+00:00",
		}

		def handle_get(url, **kw):
			payload = make_checkin_me_payload(
				balance=state["balance"],
				progress=state["step"],
				last_updated=state["last_updated"],
			)
			payload["response"]["promotions"].insert(
				0,
				make_bingflyout_promo(
					completed=state["completed"],
					current_step=state["step"],
					total_steps=7,
					title_arg0=state["arg0"],
					title_arg1=1,
				),
			)
			return FakeResponse(200, payload)

		def handle_post(url, json=None, headers=None, **kw):
			self.assertEqual(json["type"], 103)
			self.assertEqual(json["amount"], 1)
			self.assertEqual(json["attributes"], {})
			self.assertEqual(json["channel"], "SAAndroid")
			self.assertEqual(json["risk_context"], {})
			self.assertEqual(headers["X-Rewards-PartnerId"], "startapp")
			self.assertEqual(headers["X-Rewards-Flights"], "rwgobig")
			state["balance"] += 5
			state["arg0"] = 1
			return FakeResponse(
				200,
				{
					"response": {
						"balance": state["balance"],
						"activity": {"p": 0, "a": {"give_points": "5"}},
					}
				},
			)

		session = FakeSession(get_handler=handle_get, post_handler=handle_post)
		res = daily_checkin.run_daily_checkin(session, self.account, access_token="tok-123", now=self.local_now)

		self.assertEqual([c["json"]["type"] for c in session.post_calls], [103])
		self.assertTrue(res.checked_in)
		self.assertTrue(res.completed)
		self.assertEqual(res.points_before, 220)
		self.assertEqual(res.points_after, 225)
		self.assertEqual(res.points_earned, 5)
		self.assertEqual(res.progress_before, (2, 7))
		self.assertEqual(res.progress_after, (2, 7))
		self.assertEqual(res.errors, ())

	def test_type_103_zero_points_returns_zero_award_without_legacy_fallback(self):
		payload = make_checkin_me_payload(balance=220, progress=2, last_updated="0001-01-01T00:00:00.0000000+00:00")
		payload["response"]["promotions"].insert(
			0,
			make_bingflyout_promo(completed=False, current_step=2, total_steps=7, title_arg0=0, title_arg1=1),
		)
		session = FakeSession(
			get_handler=lambda url, **kw: FakeResponse(200, payload),
			post_handler=lambda url, **kw: FakeResponse(200, {"response": {"balance": 220, "activity": {"p": 0}}}),
		)

		res = daily_checkin.run_daily_checkin(session, self.account, access_token="tok-123", now=self.local_now)

		self.assertEqual([c["json"]["type"] for c in session.post_calls], [103])
		self.assertFalse(res.checked_in)
		self.assertEqual(res.points_earned, 0)
		self.assertEqual(res.reason, "zero_award")
		self.assertEqual(res.errors, ())


if __name__ == "__main__":
	unittest.main()
