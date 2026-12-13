"""Unit tests for Mobile Perks (Daily Check-In + Read-to-Earn) integration in main.py."""

import contextlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(REPO_ROOT / "src"))

import accounts
import daily_checkin
import main
import read_to_earn
import run_record


class MainMobilePerksCliTests(unittest.TestCase):
	def test_run_plan_positional_backward_compat_and_defaults(self):
		legacy = main.RunPlan(True, True, False, 7, True)
		self.assertEqual(legacy.mobile, False)
		self.assertEqual(legacy.daily_checkin, False)
		self.assertEqual(legacy.read_to_earn, False)
		self.assertEqual(legacy.mobile_perks_only, False)

	def test_cli_mobile_perks_flags_and_env_overrides(self):
		cases = (
			([], {}, main.RunPlan()),
			(
				["--daily-checkin", "--read-to-earn"],
				{},
				main.RunPlan(daily_checkin=True, read_to_earn=True),
			),
			(
				["--no-daily-checkin", "--no-read-to-earn"],
				{"DAILY_CHECKIN": "1", "READ_TO_EARN": "true"},
				main.RunPlan(daily_checkin=False, read_to_earn=False),
			),
			(
				[],
				{"DAILY_CHECKIN": "yes", "READ_TO_EARN": "1"},
				main.RunPlan(daily_checkin=True, read_to_earn=True),
			),
			(
				["--mobile-perks-only"],
				{"ENABLE_MOBILE_SEARCH": "1"},
				main.RunPlan(mobile=False, daily_checkin=True, read_to_earn=True, mobile_perks_only=True),
			),
			(
				["--mobile-perks-only", "--no-daily-checkin"],
				{},
				main.RunPlan(mobile=False, daily_checkin=False, read_to_earn=True, mobile_perks_only=True),
			),
			(
				["--mobile-perks-only", "--no-read-to-earn"],
				{},
				main.RunPlan(mobile=False, daily_checkin=True, read_to_earn=False, mobile_perks_only=True),
			),
			(
				["--mobile-perks-only", "--mobile"],
				{},
				main.RunPlan(mobile=True, daily_checkin=True, read_to_earn=True, mobile_perks_only=True),
			),
		)
		for flags, env, expected in cases:
			with (
				self.subTest(flags=flags, env=env),
				mock.patch.dict(os.environ, env, clear=True),
				mock.patch.object(main.os.path, "isfile", return_value=False),
				mock.patch.object(main, "main", return_value=0) as runner,
			):
				rc = main.cli(["--unattended", *flags])
				self.assertEqual(rc, 0)
				runner.assert_called_once_with(unattended=True, plan=expected)


class MainMobilePerksExecutionTests(unittest.TestCase):
	def setUp(self):
		self.temp = self.enterContext(tempfile.TemporaryDirectory())
		self.account = accounts.Account(
			name="r2e-test",
			user_data_dir=os.path.join(self.temp, "r2e-test"),
			profile_name="Default",
		)
		os.makedirs(self.account.user_data_dir, exist_ok=True)
		self.old_plan = main._plan
		self.old_started = main._account_started
		self.old_ran = main._account_ran

	def tearDown(self):
		main._plan = self.old_plan
		main._account_started = self.old_started
		main._account_ran = self.old_ran

	def test_run_mobile_perks_uses_http_without_starting_edge_when_token_cached(self):
		main._plan = main.RunPlan(daily_checkin=True, read_to_earn=True)
		checkin_ok = daily_checkin.DailyCheckInResult(checked_in=True, points_earned=5, completed=True, progress_after=(1, 7))
		read_ok = read_to_earn.ReadToEarnResult(articles_read=10, points_earned=30, completed=True, progress_after=(30, 30))

		with (
			mock.patch.object(read_to_earn, "has_usable_cached_token", return_value=True),
			mock.patch.object(main, "_start_account_driver") as start_mock,
			mock.patch.object(daily_checkin, "run_daily_checkin", return_value=checkin_ok) as checkin_mock,
			mock.patch.object(read_to_earn, "run_read_to_earn", return_value=read_ok) as read_mock,
			mock.patch.object(run_record, "emit") as emit_mock,
		):
			main._run_mobile_perks(self.account, driver=None)

		start_mock.assert_not_called()
		checkin_mock.assert_called_once()
		read_mock.assert_called_once()
		self.assertEqual(checkin_mock.call_args.args[0], read_mock.call_args.args[0])
		events = [(c.args[0], c.kwargs.get("task"), c.kwargs.get("outcome")) for c in emit_mock.call_args_list]
		self.assertEqual(
			events,
			[
				("task_start", "daily_checkin", None),
				("task_end", "daily_checkin", "ok"),
				("task_start", "read_to_earn", None),
				("task_end", "read_to_earn", "ok"),
			],
		)

	def test_run_mobile_perks_falls_back_to_provided_driver_on_401(self):
		main._plan = main.RunPlan(daily_checkin=True, read_to_earn=False)
		fake_driver = mock.Mock(name="provided_driver")
		unauth = daily_checkin.DailyCheckInResult(skipped=True, reason="unauthorized", errors=("401",))
		checkin_ok = daily_checkin.DailyCheckInResult(checked_in=True, points_earned=5, completed=True)

		with (
			mock.patch.object(read_to_earn, "has_usable_cached_token", return_value=True),
			mock.patch.object(main, "_start_account_driver") as start_mock,
			mock.patch.object(daily_checkin, "run_daily_checkin", side_effect=[unauth, checkin_ok]) as checkin_mock,
		):
			main._run_mobile_perks(self.account, driver=fake_driver)

		start_mock.assert_not_called()
		self.assertEqual(checkin_mock.call_count, 2)
		self.assertIsNot(checkin_mock.call_args_list[0].args[0], fake_driver)
		self.assertIs(checkin_mock.call_args_list[1].args[0], fake_driver)

	def test_run_account_mobile_perks_only_skips_desktop_and_mobile_search(self):
		main._plan = main.RunPlan(daily_checkin=True, read_to_earn=True, mobile_perks_only=True)
		with (
			mock.patch.object(main, "_start_account_driver") as start_mock,
			mock.patch.object(main, "_run_mobile_perks") as perks_mock,
			mock.patch.object(main.rewards_tasks, "RewardsTaskUtils") as tasks_cls,
			mock.patch.object(run_record, "emit") as emit_mock,
		):
			started = main.run_account(self.account)

		self.assertTrue(started)
		self.assertTrue(main._account_started)
		self.assertTrue(main._account_ran)
		start_mock.assert_not_called()
		tasks_cls.assert_not_called()
		perks_mock.assert_called_once_with(self.account, driver=None)
		account_end = [c for c in emit_mock.call_args_list if c.args[0] == "account_end"][0]
		self.assertTrue(account_end.kwargs["started"])
		self.assertTrue(account_end.kwargs["ran_tasks"])

	def test_run_account_desktop_only_calls_perks_before_quit_and_after_state(self):
		main._plan = main.RunPlan(read_state=True, mobile=False, daily_checkin=True, read_to_earn=False)
		driver = mock.Mock()
		events = []
		fake_tasks = mock.Mock()
		fake_tasks.elements = mock.Mock()
		fake_tasks.complete_all_tasks.side_effect = lambda: events.append("desktop_tasks")

		with (
			mock.patch.object(main, "_start_account_driver", return_value=driver),
			mock.patch.object(main, "_quit_driver", side_effect=lambda d, n: events.append("quit_driver")),
			mock.patch.object(main.rewards_tasks, "RewardsTaskUtils", return_value=fake_tasks),
			mock.patch.object(main.rewards_state, "read_state", side_effect=lambda d, e: events.append("read_state") or main.rewards_state.RewardsState()),
			mock.patch.object(main, "_run_mobile_perks", side_effect=lambda a, driver=None: events.append(("perks", driver))),
			mock.patch.object(run_record, "emit"),
		):
			started = main.run_account(self.account)

		self.assertTrue(started)
		self.assertEqual(events, ["read_state", "desktop_tasks", ("perks", driver), "read_state", "quit_driver"])

	def test_run_account_mobile_true_calls_perks_in_fresh_mobile_session(self):
		main._plan = main.RunPlan(read_state=True, mobile=True, daily_checkin=True, read_to_earn=True)
		desktop_driver = mock.Mock(name="desktop")
		mobile_driver = mock.Mock(name="mobile")
		events = []
		fake_tasks = mock.Mock()
		fake_tasks.complete_all_tasks.side_effect = lambda: events.append("desktop_tasks")

		with (
			mock.patch.object(main, "_start_account_driver", side_effect=[desktop_driver, mobile_driver]),
			mock.patch.object(main, "_quit_driver", side_effect=lambda d, n: events.append(("quit", d))),
			mock.patch.object(main.rewards_tasks, "RewardsTaskUtils", return_value=fake_tasks),
			mock.patch.object(main.rewards_state, "read_state", side_effect=lambda d, e: events.append(("read_state", d)) or main.rewards_state.RewardsState()),
			mock.patch.object(main.mobile_search, "run_mobile_searches", side_effect=lambda d, progress_cb=None: events.append(("mobile_search", d))),
			mock.patch.object(main, "_run_mobile_perks", side_effect=lambda a, driver=None: events.append(("perks", driver))),
			mock.patch.object(run_record, "emit"),
		):
			started = main.run_account(self.account)

		self.assertTrue(started)
		self.assertEqual(
			events,
			[
				("read_state", desktop_driver),
				"desktop_tasks",
				("quit", desktop_driver),
				("mobile_search", mobile_driver),
				("perks", mobile_driver),
				("read_state", mobile_driver),
				("quit", mobile_driver),
			],
		)

	def test_run_mobile_in_fresh_session_runs_perks_via_http_if_mobile_driver_fails_and_token_cached(self):
		main._plan = main.RunPlan(mobile=True, daily_checkin=True, read_to_earn=True)
		with (
			mock.patch.object(main, "_start_account_driver", return_value=None),
			mock.patch.object(read_to_earn, "has_usable_cached_token", return_value=True),
			mock.patch.object(main, "_run_mobile_perks") as perks_mock,
			mock.patch.object(run_record, "emit"),
		):
			main._run_mobile_in_fresh_session(self.account)

		perks_mock.assert_called_once_with(self.account, driver=None)

	def test_exceptions_in_perks_never_fail_run_account(self):
		main._plan = main.RunPlan(daily_checkin=True, read_to_earn=True, mobile_perks_only=True)
		with (
			mock.patch.object(read_to_earn, "has_usable_cached_token", return_value=True),
			mock.patch.object(daily_checkin, "run_daily_checkin", side_effect=RuntimeError("checkin exploded")),
			mock.patch.object(read_to_earn, "run_read_to_earn", side_effect=ValueError("r2e exploded")),
			mock.patch.object(run_record, "emit") as emit_mock,
		):
			started = main.run_account(self.account)

		self.assertTrue(started)
		outcomes = [c.kwargs.get("outcome") for c in emit_mock.call_args_list if c.args[0] == "task_end"]
		self.assertEqual(outcomes, ["fail", "fail"])


if __name__ == "__main__":
	unittest.main()
