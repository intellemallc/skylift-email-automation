# Email discovery automation: Phase 1

This phase uses a single headed browser with a persistent profile. It reads creators from a CSV, collects business contact info from each YouTube channel's About panel, and writes the results to CSV files in `data/`. A local HTML/JS/CSS dashboard controls the runs.

## Setup (once)

```powershell
uv sync                                   # create .venv and install Playwright
copy .env.example .env                    # optional: adjust settings
uv run playwright install chromium        # only needed if BROWSER_CHANNEL=chromium
```

The default browser is your installed Google Chrome (`BROWSER_CHANNEL=chrome`).

## Run

```powershell
uv run main.py                            # dashboard at http://127.0.0.1:8765
```

Steps in the dashboard:
1. Click **Open setup browser**, sign in to Google/YouTube and install any extensions, then close that window.
2. Click **Check session** to confirm the sign-in and extensions persisted.
3. In **Creators**, type a name and YouTube link and click **Add and run**, or drop a CSV (`name,youtube_url`). `samples/input_sample.csv` is an example.
4. Click **Start run**. In the default `auto` mode the worker handles the CAPTCHA checkbox and Submit. Image challenges need the solver configuration below. Failed reveals are recorded and the worker continues without waiting for you.

## Discovery methods

Each one is switched on or off in `.env`. They run cheapest first, and with `STOP_WHEN_FOUND=true` the run moves to the next creator once an email tied to the channel is found.

| Setting | Method | What it does |
|---|---|---|
| `METHOD_YOUTUBE=true` | YouTube | About panel: description emails, links, business email |
| `METHOD_DIRECT_SEARCH=true` | Websites and search | Opens the channel's own links (sites, Linktree and similar) and web-search results, follows contact/about pages, collects listed emails |
| `METHOD_LINKEDIN=true` | LinkedIn | Finds and opens the profile, opens ContactOut first and then SalesQL, and collects emails from each panel |

Web search (used to find websites and LinkedIn profiles) is set by `SEARCH_ENGINE`, a list tried in order: `google` (normal Google search in the browser, and you solve any CAPTCHA), `exa` (Exa API, needs `EXA_API_KEY`, capped by `EXA_DAILY_SEARCH_LIMIT` / `EXA_DAILY_BUDGET_USD`), for example `google,exa`, or `off`.

LinkedIn needs you signed in to LinkedIn and the extensions in the profile (use `uv run main.py setup`). `LINKEDIN_REVEAL=auto` opens ContactOut and then SalesQL, with at most one tab click and one reveal click per extension per profile; reveals may spend your credits. Cached emails are collected without a reveal click. Missing tabs or emails are recorded and the next extension is tried. `LINKEDIN_REVEAL=handoff` keeps manual reveals; `off` only records the profile. `LINKEDIN_EXTENSION_TIMEOUT_SEC=15` bounds each loading phase. `LINKEDIN_STEP_DELAY_MIN=3` and `LINKEDIN_STEP_DELAY_MAX=5` randomize pauses before navigation and extension actions. The dashboard shows confirmed panel opens and reveal clicks; `usage.csv` also records tab clicks, and per-profile evidence includes counts and statuses. These are action counts, not provider credit balances.

Local extension browser fixtures use mocked panels without provider requests or credits. To run them in PowerShell, set `$env:RUN_BROWSER_TESTS="1"`, then run `uv run python -m unittest tests.test_linkedin -v`. They require permission to launch Playwright and Chrome.

Each email gets an identity status: `channel_listed`, `channel_linked_site`, `site_links_channel`, `channel_linked_profile` and `profile_links_channel` tie it to the channel. `unconfirmed` and `name_match_unconfirmed` mean it was found by name only, and it is never treated as the creator's email.

Evidence per creator: `data/raw/<id>.json` (YouTube), `<id>.direct_search.json`, `<id>.linkedin.json`.

## Emails page (http://127.0.0.1:8765/emails)

Add addresses (paste them, or **Add emails from Discovery**). Each one gets free checks that send nothing: format, whether the domain can receive mail (DNS), and role or throwaway flags. Approve the ones you want to contact, select them, write your subject and message, and **Send to selected**. The emails go from your connected Gmail, one at a time (`GMAIL_SEND_DELAY_SEC`, `GMAIL_DAILY_SEND_LIMIT`). Bounces are read from Gmail automatically every 5 minutes, or on **Check bounces**:

| Delivery status | Meaning |
|---|---|
| Sent, no bounce yet | Gmail accepted it and nothing came back (doesn't prove the mailbox exists) |
| Bounced: address invalid | Mailbox or domain doesn't exist (5.1.x) |
| Rejected: blocked | Refused by the receiving server's policy or spam filter (5.7.x) |
| Delayed, retrying | Temporary failure; Gmail keeps trying |

### Gmail setup (free, once)

1. Go to https://console.cloud.google.com/ and create a project.
2. **APIs & Services > Library**: enable **Gmail API**.
3. **OAuth consent screen**: choose External, fill in the app name and your email, and add your Gmail under **Test users**.
4. **Credentials > Create credentials > OAuth client ID > Desktop app**. Download the JSON and save it as `secrets/gmail_credentials.json`.
5. On the Emails page, click **Connect Gmail** and allow access. The token is saved in `secrets/gmail_token.json` (git-ignored). Apps in Testing mode need a reconnect about once a week.

## CLI (no dashboard)

```powershell
uv run main.py setup                      # open profile in a normal browser for sign-in/extensions
uv run main.py close                      # close a setup browser still running (even with no window)
uv run main.py check                      # verify session + extensions persist
uv run main.py add "Marques Brownlee" https://www.youtube.com/@mkbhd --run   # one creator, run now
uv run main.py import samples\input_sample.csv
uv run main.py run --limit 3              # process 3 queued creators
uv run main.py run --include-failed       # also retry failed ones
uv run main.py status                     # task counts
uv run python -m unittest discover -s tests -t . -v
```

## Files

| Path | Purpose |
|---|---|
| `data/input.csv`, `tasks.csv`, `usage.csv`, `results.csv` | Storage (see System.txt §3) |
| `data/raw/<creator_id>.json` | Evidence per creator: description, links, details |
| `data/session_check.json` | Result of the last session check |
| `profiles/<PROFILE_ID>/` | Browser profile (cookies and logins). Keep it private. |
| `core/` | CSV storage, task queue, usage tracker, browser manager, worker |
| `discovery/youtube.py` | YouTube About-panel extraction |
| `web/` | Dashboard UI (HTML/JS/CSS), served by `dashboard.py` |

## Notes and limits

- YouTube waits a random 3–5 seconds before opening a channel or About panel, reading the panel, revealing an email, and submitting verification. Adjust `YT_STEP_DELAY_MIN` and `YT_STEP_DELAY_MAX` in `.env`; set both to `0` to disable. Each delay is logged, and Stop remains responsive during pauses.
- The hidden "View email address" button is controlled by `YT_REVEAL_EMAIL`: `auto` handles verification without operator pauses, `assist` clicks the button and waits for you, `manual` leaves the whole reveal step to you, and `off` skips it. Daily reveals are capped by `YT_REVEAL_DAILY_LIMIT` (a local cap, not a statement of YouTube's quota).
- In `auto` mode missing sign-in, consent pages and whole-page traffic blocks are recorded and skipped. Initial account sign-in still uses the setup browser. Automatic reveal failures do not mean a hidden email was collected: inspect the task note and saved evidence.
- Google may refuse sign-in inside the automated window. Sign in through the setup browser instead.
- Re-uploading the same channel does not duplicate creators or tasks. Tasks left `running` after a crash are re-queued on startup.

## Automatic CAPTCHA handling

For hardware, software and integration requirements for running image analysis on the same computer, see [Local LLM system requirements](LOCAL_LLM_REQUIREMENTS.md).

When an image CAPTCHA appears during a YouTube business email reveal, the app saves a PNG of the CAPTCHA panel (instructions and images) under `data/captcha/youtube/`. Filenames include a UTC timestamp and task ID when available; the Activity log shows the saved path. Changed grids get new screenshots, while repeated checks of the same grid do not create duplicates. Capture works in `auto`, `assist` and `manual` reveal modes, including when no solver is configured. Screenshots stay in the git-ignored `data/` directory.

Set `CAPTCHA_PROVIDER=glm` to send each cropped grid and its OCR instruction text to `GLM-4.6V-Flash` at the RunPod endpoint configured in `captcha_ui.py`. The worker reads the saved `PROMPT` from that file for every request. Responses such as `<|begin_of_box|>6,7,9<|end_of_box|>` select tiles 6, 7 and 9. The worker waits a random 1–2 seconds before each tile click and Verify, and analyzes replacement grids in subsequent rounds. The standalone UI server is optional for this flow. Invalid responses and changed grids are checked before clicks. GLM requests time out after at most 120 seconds, bounded by the remaining CAPTCHA timeout, and Stop is checked when the request returns and during click delays. Restart the dashboard after changing the provider in `.env`.

Keep the existing Chrome profile. Set these values in `.env`, then restart the
dashboard (configuration is loaded at startup):

```dotenv
YT_REVEAL_EMAIL=auto
CAPTCHA_PROVIDER=2captcha
CAPTCHA_API_KEY=your_api_key
CAPTCHA_TIMEOUT_SEC=180
CAPTCHA_MAX_ROUNDS=6
```

A funded 2Captcha account is required when using `CAPTCHA_PROVIDER=2captcha`. With
`CAPTCHA_PROVIDER=none`, the worker still attempts the checkbox and Submit; if an
image challenge opens, it records `hidden_captcha_solver_not_configured` and moves
on. Putting a placeholder key in the file does not enable working recognition.

The integration uses [2Captcha's GridTask API](https://2captcha.com/api-docs/grid):
it sends a cropped challenge image and its instructions, receives tile numbers,
and clicks those tiles in the existing browser session. It does not send browser
cookies or use tokens created in a separate browser. Image recognition may be
performed by the provider's workers. The user of this app does not need to click
through the challenge.

Each image round creates a separately billed task; replacement tiles can require
multiple rounds. `CAPTCHA_MAX_ROUNDS` bounds requests per reveal, and
`CAPTCHA_TIMEOUT_SEC` bounds the solve loop. Requests already accepted by the
provider may still be billed if you stop or time out. Created/ready task counts
and returned costs are recorded in `data/usage.csv`; keys and images are not.
2Captcha API requests time out after at most 15 seconds each, so Stop can take that long
to be observed during a request. No paid requests are made unless a provider and
key are configured and an image challenge actually appears.

Supported image challenges are square 3x3/4x4 reCAPTCHA v2 grids, including
replacement-image rounds. Audio challenges, site traffic blocks, unsupported
layouts and rejected solutions get explicit failure statuses. Success on live
YouTube cannot be guaranteed; the browser integration must be verified against
the current page and an actual configured solver.
