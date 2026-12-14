# Changelog

All notable changes to this project are documented in this file.

## [1.1.0] - 2026-12-14

### Highlights
- **Mobile Daily Check-In (`src/daily_checkin.py`)**: Opt-in automation for the 7-day Bing Mobile streak using the Bing Android `DAILY_CHECK_IN_V2` (`type=103`) flow and `SAAndroid` + `startapp`/`rwgobig` headers, staying synced with both Bing Mobile and the `Bing App Streak` web card.
- **Mobile Read-to-Earn (`src/read_to_earn.py`)**: Opt-in automation earning up to 30 points/day across 10 articles via the mobile OAuth `dapi/me/activities` API, with dynamic offer discovery, human-like randomized delays, retry/reauth handling, and early stop at daily cap.
- **All-in-One `run_rewards.bat` & `src/main.py` Integration**: Runs Mobile Perks right after Mobile Search (or at the end of Desktop when `--no-mobile` is used), with `--mobile-perks-only` skipping Desktop tasks, Mobile Search, and Ollama checks.

### Added
- `src/daily_checkin.py` and `src/read_to_earn.py` with per-account `.r2e_oauth_token.json` caching, `refresh_token` rotation (including required `scope`), and non-raising error isolation so failures never abort an account run.
- CLI flags in `src/main.py` and `run_rewards.bat`: `--daily-checkin`, `--no-daily-checkin`, `--read-to-earn`, `--no-read-to-earn`, and `--mobile-perks-only`.
- Environment variables in `.env.example` and `setup.bat`: `DAILY_CHECKIN=0`, `READ_TO_EARN=0`, `READ_TO_EARN_COUNTRY=vn` (opt-in; all default to OFF when unset).
- Unit test suites `tests/test_daily_checkin.py`, `tests/test_read_to_earn.py`, and `tests/test_main_mobile_perks.py` while preserving the `tests/test_cli_output.py` no-flag golden baseline.

### Changed
- `run_rewards.bat` updated to forward Mobile Perks flags, read `DAILY_CHECKIN` / `READ_TO_EARN` from `.env`, and skip Ollama startup checks under `--mobile-perks-only`.
- `README.md` and `README_SETUP.md` updated with repository links (`DuyThuc12/rewards-farmer-auto-aio`), Mobile Perks documentation, and Microsoft Services Agreement risk warnings.
- `.gitignore` updated to ignore `.r2e_oauth_token.json`.

### Testing
- Verified 5 consecutive days of live Mobile Check-In + Read-to-Earn runs and a full end-to-end AIO `run_rewards.bat` run (`result="ok"`, `exit_code=0`).
- Full unit test suite: 527 tests passing (`skipped=7` pre-existing `REWARDS_BROWSER_TESTS=1` browser/display tests).

## [1.0.0] - 2026-12-09

### Added
- Integrated CDP-based Mobile Search (`src/mobile_search.py`) with 3-step search recovery.
- Interactive Windows `setup.bat` and all-in-one `run_rewards.bat` runner with Virtual Desktop isolation (`USE_VIRTUAL_DESKTOP`) and `--no-pause` Task Scheduler support.
- Refreshed Rewards/Bing selectors, Wikipedia visual search image fetching, and English documentation (`README.md`, `README_SETUP.md`).
