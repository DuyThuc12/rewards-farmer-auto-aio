# DuyThuc12/rewards-farmer-auto-aio

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Unit Tests](https://github.com/DuyThuc12/rewards-farmer-auto-aio/actions/workflows/unit-tests.yml/badge.svg)](https://github.com/DuyThuc12/rewards-farmer-auto-aio/actions/workflows/unit-tests.yml)
[![Windows Tests](https://github.com/DuyThuc12/rewards-farmer-auto-aio/actions/workflows/windows-tests.yml/badge.svg)](https://github.com/DuyThuc12/rewards-farmer-auto-aio/actions/workflows/windows-tests.yml)
[![Latest Release](https://img.shields.io/github/v/release/DuyThuc12/rewards-farmer-auto-aio)](https://github.com/DuyThuc12/rewards-farmer-auto-aio/releases/latest)

Automated Microsoft Rewards farming for **Desktop + Mobile Search + Mobile Perks (Daily Check-In & Read-to-Earn)**, with Windows Virtual Desktop isolation, resilient Bing search recovery, and one-click Windows setup scripts.

Forked from [User0332/rewards-farmer](https://github.com/User0332/rewards-farmer) (based on [https://youtu.be/4qdPcMNaioA](https://youtu.be/4qdPcMNaioA)).

A Windows desktop app built on the upstream farmer, with setup, run history and a schedule, lives in [mardausdennis/rewards-farmer-app](https://github.com/mardausdennis/rewards-farmer-app).

## Highlights in This Fork

- **Integrated Mobile Search (`src/mobile_search.py`)**: Completes mobile Bing searches via CDP mobile emulation (iPhone / iOS user agent, viewport, touch) in a clean Edge session so mobile points credit reliably.
- **Mobile Perks (`src/daily_checkin.py`, `src/read_to_earn.py`)**: Opt-in **Daily Check-In** (`DAILY_CHECKIN_V2`, `type=103`, 7-day streak) and **Read-to-Earn** (up to 30 pts/day across 10 articles) via mobile OAuth + per-account `.r2e_oauth_token.json` caching, fully integrated into `run_rewards.bat` AIO and `--mobile-perks-only`.
- **One-Click Windows Setup & Runner**: Interactive `setup.bat` (Python, Ollama + `llama3.2`, `venv`, `.env`, Desktop shortcut, first-time Edge sign-in) and all-in-one `run_rewards.bat` (supports `--no-pause` for Task Scheduler and `--mobile-perks-only`) plus standalone `run_mobile_search.bat`.
- **Resilient Bing Search Recovery**: Verifies navigation and results container rendering on both desktop and mobile with automatic 3-step recovery (`reload` → `bing home` → `direct search URL`).
- **Updated Selectors & Visual Search Diagnostics**: Refreshed Rewards/Bing selectors, improved runtime `.env` handling, and automatic Wikipedia image fetching with better diagnostics for the Visual Search task.

## Table of Contents

- [Highlights in This Fork](#highlights-in-this-fork)
- [Quick Start (Windows)](#quick-start-windows)
- [Core Setup & Running Instructions](#core-setup--running-instructions)
	- [Installing Dependencies](#installing-dependencies)
	- [Configuration Script](#configuration-script)
	- [Where search queries come from](#where-search-queries-come-from)
	- [Single Profile Setup](#single-profile-setup)
- [Mobile Search](#mobile-search)
- [Mobile Perks (Daily Check-In & Read-to-Earn)](#mobile-perks-daily-check-in--read-to-earn)
- [If Edge will not start](#if-edge-will-not-start)
- [Running more than one account](#running-more-than-one-account)
- [Docker](#docker)
- [Logging](#logging)
- [Conditional runs and records](#conditional-runs-and-records)
- [Windows Virtual Desktop (Windows only)](#windows-virtual-desktop-windows-only)

## Quick Start (Windows)

For the fastest setup on a new Windows PC, use the included interactive batch scripts (see [`README_SETUP.md`](README_SETUP.md) for the full step-by-step guide):

1. Clone or download this repository:
   ```sh
   git clone https://github.com/DuyThuc12/rewards-farmer-auto-aio.git
   cd rewards-farmer-auto-aio
   ```
2. Double-click **`setup.bat`** to automatically check Python 3.12+, optionally install Ollama + `llama3.2`, create `venv`, install dependencies, generate `.env`, create a Desktop shortcut, and open Edge for first-time sign-in.
3. Run **`run_rewards.bat`** (or `Run_Rewards_Bot.bat` on your Desktop) each day to complete Desktop tasks, Mobile Search, and optional Mobile Perks (Daily Check-In & Read-to-Earn when enabled in `.env` or via flags) on an isolated Virtual Desktop.

> [!TIP]
> **Ollama on Windows:** Disable Ollama auto-startup (**Task Manager → Startup apps → Ollama → Disable**) so the bot can start and call Ollama cleanly without tray-app conflicts.

For **Windows Task Scheduler** (exit without waiting for a keypress):
```sh
run_rewards.bat --no-pause
```

## Core Setup & Running Instructions

> [!IMPORTANT]
> Use at your own risk. Microsoft may take action against your account for using automated scripts to gain rewards points. The YouTube video contains more details about the techniques implemented to avoid detection of this script.

Clone the repository:

```sh
git clone https://github.com/DuyThuc12/rewards-farmer-auto-aio.git
cd rewards-farmer-auto-aio
```

### Installing Dependencies

You must have **Python 3.12+** installed. You can install dependencies either with `venv` + `pip` or with Poetry:

**Option A — `venv` + `requirements.txt` (used by `setup.bat`):**

Windows (PowerShell)
```sh
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Option B — Poetry:**

Activate the virtual environment & install dependencies (you may have to use `python -m poetry` instead of `poetry`).

If `iex (poetry env activate)` fails with *"Cannot bind argument to parameter 'Command' because it is null"*, `poetry install` did not create an environment. Run `python --version` first: an older Python leaves poetry with nothing to activate, and the message explaining that goes to stderr rather than into `iex`.

Windows (PowerShell)

```sh
poetry install
iex (poetry env activate)
```

\*nix (Bash)

```sh
poetry install
eval $(poetry env activate)
```

You must also have a [webdriver for Microsoft Edge](https://learn.microsoft.com/en-us/microsoft-edge/webdriver/?tabs=c-sharp) installed. If you already have the Edge Browser installed, Selenium Manager normally handles this automatically.

### Configuration Script

At this point you can run the config script using `python src/init-config.py`, which will walk you through the available configuration options. However, it is still recommended that you continue reading the rest of this README before doing so to fully understand each option.

Running `init-config.py` with the `--manage-accounts` flag (shown below) will allow you to add, remove, and sign in to accounts without reconfiguring the entire project.

```sh
py .\src\init-config.py --manage-accounts
```

For signing into multiple accounts properly, see the [relevant notice](#proper-signin-notice).

### Where search queries come from

The bot needs short strings to type into Bing. Two backends produce them, set with `QUERY_SOURCE`:

| `QUERY_SOURCE` | Needs | Notes |
| --- | --- | --- |
| `llm` (default) | OpenRouter or Ollama account + model | `llm` via Ollama is the current behaviour |
| `trends` | nothing | Google Trends, Wikipedia and Bing autosuggest |

```sh
QUERY_SOURCE=trends python src/main.py          # bash
$env:QUERY_SOURCE="trends"; python src/main.py  # PowerShell
```

`trends` needs no account, no API key and no model download, so the LLM setup below is optional if you use it. If every feed is unreachable it falls back to `nouns.txt` rather than failing the run.

If you would like to use LLMs, you should configure an LLM provider through a `.env` file in the project root. The script talks to either OpenRouter or a local OpenAI-compatible LLM endpoint depending on `LLM_PROVIDER`.

A sample `nouns.txt` file is included in the project root and can be modified by the user to contain seed words for an LLM to complete 20 searches. The wordlist should be separated by newline.

Example `.env` values:

```env
QUERY_SOURCE=llm
LLM_PROVIDER=local
LOCAL_LLM_BASE_URL=http://localhost:11434/v1
LOCAL_LLM_MODEL=llama3.2

# Or use OpenRouter instead
# LLM_PROVIDER=openrouter
# OPENROUTER_API_KEY=your_key_here
# OPENROUTER_MODEL=openai/gpt-4o-mini

# Optional: enable mobile searches & Windows Virtual Desktop
ENABLE_MOBILE_SEARCH=true
USE_VIRTUAL_DESKTOP=true
CLEANUP_VIRTUAL_DESKTOP=true

# Optional: enable Mobile Perks (Daily Check-In & Read-to-Earn; opt-in)
# DAILY_CHECKIN=1
# READ_TO_EARN=1
# READ_TO_EARN_COUNTRY=vn
```

For OpenRouter, the code uses the OpenAI-compatible chat completions API at `https://openrouter.ai/api/v1/chat/completions`. For local models, the endpoint must also be OpenAI-compatible. More configuration options can be found in [`.env.example`](.env.example).

If the configuration options are not provided, they default to `LLM_PROVIDER=local`, `LOCAL_LLM_BASE_URL=http://localhost:11434/v1`, `LOCAL_LLM_MODEL=gemma4:cloud`, and `OPENROUTER_MODEL=openrouter/free`.

For the visual search task, the bot automatically downloads a random image from Wikipedia to `visual_search.jpg` in the project root when the task is available and not yet completed for the day. You can also generate one manually with `python src/random_image_for_visual_search.py` or provide your own image at `VISUAL_SEARCH_IMAGE_PATH` in `src/rewards_tasks.py`.

### Single Profile Setup

> [!TIP]
> It is recommended to configure `REWARDS_ACCOUNTS` rather than run the script using the default configuration from this section, even if you are running only one account. This allows each profile to be isolated by a named data directory and makes it easier to add another account later.
>
> You can do this using the [configuration script](#configuration-script) or by [manual configuration](#running-more-than-one-account). This method will create entirely new profiles separate from the default profile discussed here, so you will have to complete sign in again.

By default, the script runs a single account using the `Default` profile in the base data directory. To sign in to this profile, you can do one of two things to launch the browser:

1. Run `setup.bat` (Step 6) or `python src/main.py` (paths are resolved from the repository, so it can be started from any directory), wait for the page to launch, and then CTRL-C to quit the application immediately.
2. Run Edge directly through `msedge --user-data-dir="<USER_DATA_DIR>" --profile-directory=Default https://rewards.bing.com https://www.bing.com`. Note that the default user data directory is `<repo>\data-dir`.

Once the browser launches, sign in to the created profile with your Microsoft account on both Bing and `rewards.bing.com`. Additionally, see the [relevant notice](#proper-signin-notice) on signing in properly.

EU Users: you may have to accept a consent banner once on `rewards.bing.com` and on the Bing search page, `bing.com`. Once you consent, your choice will be saved for future runs using the same profile, so you will not need to interact with the banner during automated runs.

The bot finds buttons by their English labels, so it starts Edge with `--accept-lang=en-US` and Rewards and Bing load in English whatever language Edge is set to. Edge saves this setting in the profile, so Bing and Rewards also show up in English when you open that profile yourself.

Close all webdriver browser instances. Run `main.py` (or `run_rewards.bat`) again; the automation should start working.

## Mobile Search

This repository includes integrated Mobile Bing Search automation (`src/mobile_search.py`) using Chrome DevTools Protocol (CDP) mobile emulation (iPhone / iOS user agent, mobile viewport, and touch emulation).

After completing Desktop tasks, the farmer closes the Desktop Edge process and launches a clean Edge session on the same virtual desktop so Desktop headers (`MSRewards/Desktop`) do not carry over and prevent Bing from crediting mobile points.

| Way to enable / run | Command or setting |
| --- | --- |
| CLI flag (integrated run) | `python src/main.py --mobile` |
| Environment variable (`.env`) | `ENABLE_MOBILE_SEARCH=true` |
| Disable even if env var is set | `python src/main.py --no-mobile` |
| Standalone mobile-only script | `python mobile_rewards_search.py` or `run_mobile_search.bat` |

Both desktop and mobile searches verify navigation to a Bing results page and container rendering, with automatic 3-step recovery (`reload` -> `bing home` -> `direct search URL`) if a query fails to confirm.

## Mobile Perks (Daily Check-In & Read-to-Earn)

Mobile **Daily Check-In** (`src/daily_checkin.py`) and **Read-to-Earn** (`src/read_to_earn.py`, up to 30 pts/day across 10 articles) are integrated into `src/main.py` and the all-in-one `run_rewards.bat` runner as **opt-in** features (both default to OFF when unset).

- **Execution order:** When enabled alongside Mobile Search, Mobile Perks run right after `mobile_search` inside the clean Mobile Edge session (before any `--read-state` after-run read). When `--no-mobile` is used, they run at the end of the Desktop phase. With `--mobile-perks-only`, Desktop tasks, Mobile Search, and Ollama checks are skipped completely.
- **Bing Android V2 check-in & token caching:** Authenticates through the signed-in Edge profile via the Bing/Start mobile OAuth flow (`prod.rewardsplatform.microsoft.com/dapi/me`) and caches `.r2e_oauth_token.json` per account inside its profile directory (`user_data_dir`)—supporting multi-account setups (`REWARDS_ACCOUNTS`) cleanly. Subsequent runs execute over HTTP with refresh-token rotation without launching an extra Edge window unless re-authorization is needed. Daily Check-In uses the Bing Android `DAILY_CHECK_IN_V2` (`type=103`) payload with `SAAndroid` + `startapp`/`rwgobig` headers so streak progress stays in sync with both Bing Mobile and the `Bing App Streak` card on `rewards.bing.com/earn`.

> [!WARNING]
> Automated API check-ins and Read-to-Earn requests interact with Microsoft Rewards mobile endpoints (`prod.rewardsplatform.microsoft.com`) outside the standard Bing mobile app. Using automated tools may violate the Microsoft Services Agreement and can result in account warnings, temporary restrictions, or suspension—use at your own risk.

| Setting / Flag | Default | Effect |
| --- | --- | --- |
| `DAILY_CHECKIN=1` (or `--daily-checkin`) | `0` / OFF | Enable mobile Daily Check-In (`--no-daily-checkin` overrides `.env` to disable). |
| `READ_TO_EARN=1` (or `--read-to-earn`) | `0` / OFF | Enable mobile Read-to-Earn articles (`--no-read-to-earn` overrides `.env` to disable). |
| `READ_TO_EARN_COUNTRY` | `vn` | Country code sent in mobile Rewards activity requests (e.g. `vn`, `us`). |
| `--mobile-perks-only` | off | Run only Daily Check-In and Read-to-Earn, skipping Desktop tasks, Mobile Search, and Ollama checks. |

Windows all-in-one `run_rewards.bat` examples:
```bat
run_rewards.bat --daily-checkin --read-to-earn --no-pause
run_rewards.bat --mobile-perks-only --no-pause
```

## If Edge will not start

When the browser fails to start, the log names the likely cause from the driver's own message, and falls back to printing that message as is. Three optional environment variables help when it does not:

| Variable | Effect |
| --- | --- |
| `MSEDGEDRIVER_PATH` | Full path to `msedgedriver` to use, instead of letting selenium look for one. Try this first on *Unable to obtain driver for MicrosoftEdge*. |
| `EDGE_BINARY` | Full path to the Edge executable, for an install selenium does not find on its own. |
| `REWARDS_DRIVER_LOG` | Path to write a verbose msedgedriver log to. On *Chrome instance exited* this log holds Edge's actual reason; attach it to a bug report. |

```sh
$env:REWARDS_DRIVER_LOG="msedgedriver.log"; python src/main.py   # PowerShell
REWARDS_DRIVER_LOG=msedgedriver.log python src/main.py          # bash
```

`src/check_selectors.py` starts Edge the same way and reads the same variables.

## Running more than one account

Rewards is per Microsoft account and the browser profile holds the sign-in, so an account here is a profile directory. `REWARDS_ACCOUNTS` takes a comma separated list, and each name gets its own directory under `data-dir`:

```sh
REWARDS_ACCOUNTS=personal,spare python src/main.py
```

Each is signed in once by hand, the same way as the single profile, using its own directory:

```
msedge --user-data-dir="<USER_DATA_DIR>\personal" --profile-directory=Default https://rewards.bing.com
```

Note that the default user data directory is `<repo>\data-dir`.

<a id="proper-signin-notice"></a>
> [!NOTE]
> When signing in to an account, whether through the above command or through the accounts manager in the configuration script, you must ensure that you sign in to the Edge profile, `rewards.bing.com`, *and* `bing.com` so that the script never accidentally uses a global account associated with your Windows account. To do this, when you launch the sign-in window either via the above command or the accounts manager, look for the profile icon in the top right hand corner of the window and click on it. If the browser does not display the desired account, click on "Profile settings" and select "Sign out" on the page that appears. The Edge window will briefly refresh. Then, click on the profile icon in the top right again. There should be a dropdown menu of accounts to choose from. Choose the correct account and sign in. Then, head to `rewards.bing.com` and `bing.com` to make sure they are both using the desired account. If they are not, sign out from those sites and then click sign in.

They run one after another, and an account that fails is reported and skipped rather than ending the run, whether it fails to start or dies partway through. Leave `REWARDS_ACCOUNTS` unset and everything behaves exactly as before, using the single profile in `data-dir`.

## Docker

Runs the bot without installing Edge, a driver or Python on the host.

```sh
docker compose build
docker compose run --rm rewards-farmer
```

The container defaults to `QUERY_SOURCE=trends`, so it needs no Ollama account and no model. Set `QUERY_SOURCE=llm` and `OLLAMA_HOST` to a reachable address to use a model instead.

**Sign in first.** The profile in `data-dir` starts logged out. Sign in from inside the container, which opens the Rewards page in a browser there and puts that browser on your screen as a web page:

```sh
docker compose run --rm --service-ports signin
```

Open <http://localhost:6080>, sign in, then close the Edge window on that screen. The container exits on its own and the profile is ready. Nothing is installed on the host, and the host operating system stops mattering, because the profile is written inside the container rather than on the host. The screen is an ordinary web page, so whatever browser you already have will do.

`--service-ports` is not optional. `docker compose run` publishes no ports without it, and the page then never loads.

One account at a time, since it is one browser window:

```sh
REWARDS_ACCOUNTS=personal docker compose run --rm --service-ports signin
```

The port is published on `127.0.0.1` only, so it is not reachable from the network. While the service is up it is showing a live Microsoft sign-in page.

Signing in signs the browser in, not just the website, so Edge may sync bookmarks and autofill into the profile it just created. `data-dir` is a bot profile living in the project directory rather than your everyday browser profile, and it is gitignored, but it is worth knowing what ends up there.

### Using a local LLM with Docker

Point the base URL to the Docker host gateway. Example `.env` for Ollama Llama 3.2:
```env
QUERY_SOURCE=llm
LLM_PROVIDER=local
LOCAL_LLM_BASE_URL=http://host.docker.internal:11434/v1
LOCAL_LLM_MODEL=llama3.2
```

If your model provider listens on localhost only, you must configure it to also listen on Docker's network bridge. Example for Ollama:
`OLLAMA_HOST=0.0.0.0:11434 ollama serve`

<details>
<summary>Why sign-in has to happen inside the container</summary>

Chromium encrypts cookie values with a key it gets from the operating system, and the container has to be able to unwrap that key to read the profile.

On **Linux** with no keyring running it falls back to a fixed key, which is true both on a plain Linux host and inside the image, so a profile signed in on such a host does carry straight in.

On **Windows** the key is wrapped with DPAPI and tied to the Windows account that wrote it, and the container has no DPAPI. A profile signed in with a normal Windows Edge window reported 73 cookies on disk, of which Edge in the container could read 19 — the ones it had just set itself — while `.MSA.Auth` and `ANON`, the ones the sign-in actually rests on, came back absent. The container starts, looks healthy and behaves as though it were logged out. **macOS** wraps the key with the login Keychain, which the container cannot reach either.

Signing in through the container sidesteps all of this: the profile is written by the same Edge that later reads it, so the two never disagree about the key.

</details>

You can still sign in with a host browser if you prefer, and on a Linux host it works. Close every window of that profile afterwards, and close them rather than killing them: Chromium allows one process per profile directory, and a browser that was killed leaves a `SingletonLock` naming the machine that wrote it, which the container reads as the profile being open somewhere else.

**Provide the visual search image on the host too.** `visual_search.jpg` is not in the repository and is not built into the image, so create it once in the project root and the compose file mounts it in:

```sh
python src/random_image_for_visual_search.py
```

Without it every other task still runs; only the visual search one fails.

Multiple accounts work the same way in the container. Sign each profile in once, one at a time, then run them together:

```sh
REWARDS_ACCOUNTS=personal docker compose run --rm --service-ports signin
REWARDS_ACCOUNTS=spare    docker compose run --rm --service-ports signin

REWARDS_ACCOUNTS=personal,spare docker compose run --rm rewards-farmer
```

`REWARDS_HEADLESS=1` is set in the image. It also works on the host if you want a run with no visible window; the pointer code needs an explicit window size in that mode, which `browser.py` sets.

## Logging

The script logs to the console. Two optional environment variables change that:

| Variable | Default | Effect |
| --- | --- | --- |
| `REWARDS_FARMER_LOG_LEVEL` | `INFO` | Set to `DEBUG` to also attach the full stack trace to every `[FAIL]` line. |
| `REWARDS_FARMER_LOG_FILE` | unset | Path to also write the log to, useful for unattended runs. |

Windows (PowerShell)
```sh
$env:REWARDS_FARMER_LOG_LEVEL="DEBUG"; $env:REWARDS_FARMER_LOG_FILE="run.log"; python src/main.py
```

\*nix (Bash)
```sh
REWARDS_FARMER_LOG_LEVEL=DEBUG REWARDS_FARMER_LOG_FILE=run.log python src/main.py
```

If you are opening an issue about a crash, running with `REWARDS_FARMER_LOG_LEVEL=DEBUG` and attaching the log is the most useful thing you can include.

## Conditional runs and records

| Flag | Effect |
| --- | --- |
| `--unattended` | Exit without waiting for Enter, for scheduled runs. |
| `--mobile` | Also run mobile searches after desktop tasks. |
| `--no-mobile` | Disable mobile searches even if `ENABLE_MOBILE_SEARCH` is set. |
| `--daily-checkin` | Run mobile Daily Check-In (`--no-daily-checkin` disables even if `DAILY_CHECKIN` is set). |
| `--read-to-earn` | Run mobile Read-to-Earn (`--no-read-to-earn` disables even if `READ_TO_EARN` is set). |
| `--mobile-perks-only` | Run only mobile Daily Check-In and Read-to-Earn (skips Desktop tasks and Mobile Search). |
| `--read-state` | Record open work before and after farming. |
| `--check-only` | Read open work without starting any tasks (still opens Edge). |
| `--only-if-open` | Run only when at least `--min-points` (default `15`) are open, or a quest step is unlocked. |
| `--min-points N` | Point threshold for `--only-if-open` (default: `15`). |
| `--run-if-unreadable` | Allow `--only-if-open` to run when the page cannot be read. |

Windows (PowerShell)
```sh
python src/main.py --only-if-open --min-points 20 --mobile --unattended
```

\*nix (Bash)
```sh
python src/main.py --check-only --unattended
```

Runs write timestamped JSONL records under `runs/`, with account and task outcomes and any requested state reads. `runs/quest-steps-today.json` tracks quest links already clicked today so an unchanged link does not trigger another conditional run. Without new flags, console output stays unchanged.

A lock under `USER_DATA_DIR` (by default `data-dir`) prevents two farmer runs from using the same profile root at once. A second run exits with code 3 before opening Edge.

## Windows Virtual Desktop (Windows only)

To run the browser on a separate Windows Virtual Desktop so searches run in the background without interrupting your current workspace:

| Variable | Default | Effect |
| --- | --- | --- |
| `USE_VIRTUAL_DESKTOP` | `false` | When `true`, automatically creates a new Windows Virtual Desktop via `Win+Ctrl+D` and launches the browser there. Windows only. |
| `SWITCH_BACK_TO_MAIN_DESKTOP` | `true` | When `true` (and `USE_VIRTUAL_DESKTOP` is enabled), automatically switches back to your starting desktop after launching Edge. |
| `SWITCH_BACK_DELAY_SECONDS` | `1.5` | Delay in seconds to wait before switching back, giving Edge time to attach its window to the new desktop. |
| `CLEANUP_VIRTUAL_DESKTOP` | `true` | When `true`, automatically closes the created worker virtual desktop via `Win+Ctrl+F4` after completing all profiles and pressing Enter, returning focus to your main desktop. |

Set these in your `.env` file or provide them as environment variables:

Windows (PowerShell)
```sh
$env:USE_VIRTUAL_DESKTOP="true"; python src/main.py
```

> [!NOTE]
> The script automatically detects which virtual desktop you started from and calculates the exact number of navigation hops so it returns directly to your starting desktop. When `CLEANUP_VIRTUAL_DESKTOP=true`, the worker desktop is safely closed after you press Enter on exit (or immediately with `--unattended`), returning you to your main desktop.

Please open up a GitHub issue if you run into any difficulties.
