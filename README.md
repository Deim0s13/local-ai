# local-ai
Local Claude-style AI setup on Apple silicon, open-source stack

Jan is the desktop chat (Claude Desktop), OpenCode is the coding agent (Claude Code), and oMLX serves the open-weight models on one local endpoint. Everything runs on one MacBook Pro (M4 Pro, 48 GB), on open-source tools, and listens on 127.0.0.1 only.

## How it fits together

```mermaid
flowchart TB
  subgraph apps["What you use"]
    jan["<b>Jan</b><br/>desktop chat, your 'Patrick' assistant"]
    oc["<b>OpenCode</b><br/>coding agent in Terminal"]
    brief["<b>Morning brief</b><br/>news, calendar, email, brew<br/>live page 127.0.0.1:8765"]
  end
  subgraph tools["Shared MCP tools"]
    research["<b>research</b><br/>web_search, fetch_page"]
    docs["<b>docs</b><br/>search_docs over your folders"]
    memory["<b>memory</b><br/>remember, recall"]
  end
  omlx["<b>oMLX</b> on 127.0.0.1:8000<br/>one OpenAI-compatible endpoint"]
  chat["<b>Chat model</b><br/>Qwen3.6-35B-A3B 4-bit"]
  code["<b>Coding model</b><br/>KAT-Coder-V2.5-Dev 4-bit"]
  searx["<b>SearXNG</b> in Podman<br/>127.0.0.1:8888"]
  home[("<b>~/.local-ai</b><br/>profile, memory, docs index,<br/>briefs, scorecards, logs")]
  scout["<b>Model scout</b><br/>monthly test, Switch / Undo"]

  jan --> tools
  oc --> tools
  apps --> omlx
  omlx --> chat
  omlx --> code
  research --> searx
  brief --> searx
  docs --> home
  memory --> home
  scout -. tests and switches .-> omlx
```

Behind it, `local-ai auto` runs every 3 minutes on weekdays: it restarts oMLX, the Jan proxy, SearXNG and the brief page if they're down, and runs brew and the brief once a day as soon as there's a network.

| Piece | Where | Started by |
|---|---|---|
| oMLX model server | 127.0.0.1:8000 | watchdog (restarts it after sleep) |
| Jan proxy (titles without thinking) | 127.0.0.1:8001 | launchd, kept alive |
| SearXNG web search | Podman, 127.0.0.1:8888 | watchdog |
| Brief page and its buttons | 127.0.0.1:8765 | launchd, kept alive |
| research, docs, memory tools | started by Jan and OpenCode on demand | |
| Your data | `~/.local-ai/`, never in this repo | |

The models shown are today's picks; `local-ai models show` gives the current ones.

## One command: `local-ai`

Everything runs through `bin/local-ai`. Prerequisites: Homebrew, and oMLX with its models in `~/.omlx`: either the app from its releases page or Homebrew (`brew tap jundot/omlx https://github.com/jundot/omlx && brew install jundot/omlx/omlx`). `local-ai` uses the Homebrew one when both are there, and the daily brew job upgrades and restarts it. When switching from the app to Homebrew, run `brew link --overwrite omlx` (the app leaves its own `omlx` launcher in `/opt/homebrew/bin` and `~/.omlx/bin`).

```sh
~/Projects/local-ai/bin/local-ai setup   # first time; safe to re-run. Links `local-ai` into your PATH
local-ai status                          # is everything up?
local-ai fix                             # bring it all back and reload the jobs
```

`local-ai help` lists the rest: `brief`, `models`, `scout`, `rag`, `memory`, `jan`, `brew`, `logs`, `start`, `stop`.

`setup` creates `~/.local-ai/` (profile, memory, logs, all outside the repo), starts oMLX and picks the coding and chat models, installs OpenCode, Jan and Podman, writes `~/.config/opencode/opencode.json`, and loads the background jobs. To choose models yourself: `CODE_MODEL=<id> CHAT_MODEL=<id> local-ai setup`, using ids from `local-ai status`.

The oMLX API key is never copied. New shells read it from `~/.omlx/settings.json` into `OMLX_API_KEY`.

### What runs by itself (weekdays only)

A watchdog (`local-ai auto`, every 3 minutes and at login, nothing on Saturday or Sunday) does two things:

- **Keeps services up.** If oMLX, SearXNG (and the Podman machine) or the brief page aren't answering, for example after sleep, it starts them. It leaves oMLX alone while the model scout is testing.
- **Runs the morning jobs once a day, when there's a network.** From 07:00, as soon as the internet is reachable, it runs the Homebrew update and then builds the morning brief. That's at home if you're up early, or when you get to the office. If you change networks halfway, the job isn't marked done and runs again on the next network. Change the start time with `DAILY_FROM="07:30"` in `~/.local-ai/settings.env`. `local-ai status` shows whether today's jobs have run; `local-ai logs` shows what the watchdog did.

Also scheduled: chat import into memory at 18:00, the monthly model scout, and the profile sync into Jan whenever you save `about-me.md`.

### Connect Jan (once, by hand)

1. In Jan, open Settings, then Model Providers, and add an OpenAI-compatible provider.
2. Set the base URL to `http://127.0.0.1:8001/v1`. That is the Jan proxy, which passes everything on to oMLX and only switches thinking off when Jan asks for a chat title, so titles name the topic instead of "Here's a thinking process". Chats still reason as before.
3. For the API key, paste the output of `jq -r .auth.api_key ~/.omlx/settings.json`. Jan stores it in its own app data, not here.
4. Add the chat model id that `local-ai status` lists, then edit that model (pencil icon) and switch on **Tools**. Without it Jan never calls the research or docs tools.
5. Create an assistant for yourself in Jan, then run `local-ai jan`. From then on its instructions stay in sync with `~/.local-ai/profile/about-me.md`: every save of that file updates Jan automatically. Quit and reopen Jan to load a change (a notification reminds you). With more than one custom assistant, set `JAN_ASSISTANT` in `~/.local-ai/settings.env`.
6. Leave Jan's own built-in search tools off, so it uses the local research, docs and memory tools instead.

### Use it

- Chat: open Jan and pick the chat model.
- Code: run `opencode` in any project folder. Edits and shell commands ask first, and `git push`, `rm` and `sudo` are blocked.
- Profile: edit `~/.local-ai/profile/about-me.md`. OpenCode reads it on every session; Jan is synced on every save (log: `~/.local-ai/logs/profile-sync.log`).
- Brew log: `~/.local-ai/logs/brew.log` (`local-ai logs brew`).

## Research and your documents

Both Jan and OpenCode get two local MCP tool servers, which `local-ai setup` installs and registers:

| Server | Tools | What it does |
|---|---|---|
| `research` | `web_search`, `fetch_page` | Searches through your own SearXNG (Podman, 127.0.0.1:8888, no API keys), then reads pages or PDFs |
| `docs` | `search_docs`, `list_sources` | Searches by meaning over folders you choose, using on-device MiniLM embeddings |

Index a folder, and re-run the same command to refresh it:

```sh
local-ai rag add ~/Documents/some-folder
local-ai rag status
local-ai rag search what did we decide about failover
```

Supported files: Markdown, text, PDF, Word, PowerPoint, Excel and HTML. The index lives in `~/.local-ai/rag/`, outside the repo. SearXNG's config and secret live in `~/.local-ai/searxng/`.

Then ask Jan or OpenCode things like "search the web for the latest OpenShift AI release and summarise it" or "what do my docs say about ticket enrichment?". Quit and reopen Jan after `local-ai setup` so it loads the new tools.

## Monthly model scout

Once a month the scout looks for new open-weight MLX models (mlx-community, lmstudio-community and unsloth) that fit in 30 GB. It tests up to three of them against your champions on a 51-task set (`evals/tasks.json`):

- coding: 10 tasks checked by unit tests, including an expression parser and a dependency sort
- reasoning: 12 puzzles and calculations with one right answer (times, time zones, percentages, scheduling, working days, probability, logic, capacity)
- knowledge: 6 factual questions
- research: 8 tasks that answer from passages, including conflicting sources, a three-note synthesis, a vendor cost comparison and dated policy versions
- tools: 5 tasks where it must pick the right tool (web search, fetch a page, remember) with the right arguments, or answer without one
- Red Hat and architecture writing: 8 tasks (including an exec rewrite and a respectful push-back) checked by a rubric plus a judge score from the chat champion
- format: 2 tasks checking exact output shape

The **coding** score picks your coding model. The **all-round** score (the average of reasoning, knowledge, research, tools and writing) picks your chat model, because that one has to handle any question you throw at it. When the test set changes, models tested before get tested again.

Quality decides, not speed: models think before they answer (thinking on, up to 16k tokens per answer), and a challenger wins on a gain of 5+ points in its role's score without losing more than 2 overall. Speed and memory are shown for information. It records all of this in `~/.local-ai/evals/<month>/scorecard.md`. The results show up in the next morning brief. You get a notification only when a challenger clearly wins; it never switches models by itself. Challengers that lose are deleted again, to save disk.

It runs by itself on weekdays only (never Saturday or Sunday; it waits for Monday), because it stops oMLX while it tests: overnight (00:00 to 06:00), or otherwise the next time the Mac is on power and idle for 15 minutes. Before it starts, a dialog asks **Run now** or **Not today**. If nobody answers within 10 minutes it runs anyway. If you come back mid-run without having said "Run now", it stops, restarts oMLX, and picks up where it left off at the next idle moment. While it runs it uses `caffeinate` so the Mac does not sleep halfway, and lets go as soon as it finishes.

Optional: to let it run overnight even when the lid is closed on power, wake the Mac at 02:00 on weekdays. This replaces any existing `pmset repeat` schedule; undo with `sudo pmset repeat cancel`.

```sh
sudo pmset repeat wakeorpoweron MTWRF 02:00:00
```

```sh
local-ai scout discover   # what's new, no downloads
local-ai scout run        # run now (a few hours with thinking on)
local-ai scout last       # latest scorecard
local-ai scout try Qwen4-35B-A3B   # test a named model against yours right now
```

`scout try` takes a model name (it picks the most popular 4-bit MLX build) or a full Hugging Face repo. It runs the same tests on that model and your current chat and coding models, then writes `~/.local-ai/evals/try-<date>/scorecard.md` and `answers.md`, the writing answers side by side and blind (Model A, B, C) with the key at the bottom, so you can judge output quality yourself. oMLX is stopped while it runs and comes back after. It doesn't count as the monthly run.

Where candidates come from, best first: models you name in `also_test` in `config/scout.json`; [llmfit](https://github.com/AlexsJones/llmfit)'s picks for this Mac per workload (coding, chat, reasoning), if it's installed (`brew install llmfit`, MIT); and the most popular new uploads from the last 45 days. Only one size of each model is tested, and uncensored fine-tunes and merges are left out.

Before downloading, it reads each model's config: models that need custom Python code or an unknown quantisation are skipped, and models in oMLX's own oQ format (or a model type your mlx-lm doesn't know yet) are tested through oMLX instead. It updates mlx-lm first, so new model types work as soon as mlx-lm supports them. If a candidate still fails to load, the next one takes its place, and the brief says why it failed. Under 8 GB is too small to replace a 30B-class model. Both champions are tested every run, and your chat model can take the coding job too. Champions, sources, size limits and the win rules live in `config/scout.json`.

## Morning brief

Every weekday morning (see *What runs by itself*) your Mac builds a short news brief: New Zealand, world, tech and AI, business and sport. Headlines come from RSS feeds (the list from newsbrief) plus your SearXNG for the last day. Stories several outlets carry come first. Your chat model summarises them in the style of your profile, following the plain-writing rules in `config/brief-style.md` (adapted from [Humanizer](https://github.com/blader/humanizer)): only facts from the source items, no hype or filler. If the brew job left anything that needs your password, it's at the top. The morning after a model scout run, it also shows a **Model check** section: the verdict, a score table, skipped models and the exact switch command if something won.

When it's ready, a notification appears; click it to open the page. The page always lives at `~/.local-ai/briefs/latest.html`, with the past week in a sidebar, so you can pin it as a browser tab. It refreshes itself when you come back to it. `local-ai brief open` opens it too. Nothing leaves your Mac apart from fetching the news, and no accounts are needed. Saturday and Sunday are skipped; `local-ai brief run` still works by hand.

```sh
local-ai brief run      # build today's brief now (2-5 min)
local-ai brief open     # open the latest one
local-ai brief last     # print it in Terminal
```

Briefs are saved as `~/.local-ai/briefs/notes/<date>.md` (kept) and are added to your document search, so you can ask Jan things like "what was in the news about Red Hat last week?". Day pages older than 30 days are deleted; the Markdown copies stay. Edit feeds and sections in `config/brief.json`. To keep it lean, each section takes at most `per_feed` new items from each feed, keeps `items_per_section` stories and shows up to `points` headlines; a section can override any of these (and `fetch_top`). Mondays also cover the weekend. Run `local-ai brief feeds` to see which feeds are dead, quiet for 60+ days or undated. The brief also opens with **Your day** (today's meetings from the Calendar app, total meeting time, your longest free block, how tomorrow starts) and **Email** (inbox mail from the Mail app since yesterday, or since Friday on Mondays: mail sent to you directly is listed first with what each sender needs; newsletter groups such as TLDR and Finextra each get an overview and highlights; everything else gets a short summary. Groups live in `email_groups` in `config/brief.json`). Both are read-only and local: add your work Google account under System Settings > Internet Accounts with Calendar and Mail switched on. No tokens or API keys; macOS asks once to let `local-ai-calendar` (a tiny Swift helper built by setup) read your calendars, and once to let it read Mail. Test them with `local-ai brief calendar` and `local-ai brief mail`. To limit which ones are used, add `BRIEF_CALENDARS="Name 1,Name 2"` or `BRIEF_MAIL_ACCOUNTS="you@work.com"` (account name or email address) to `~/.local-ai/settings.env`.

**Move to Trash for newsletters.** Each newsletter tab (TLDR, Finextra) has a **Move to Trash** button. It moves only the emails that brief summarised, skips flagged ones, and puts them in Trash (restorable), never deletes them for good; **Undo** moves them back. The button works on the live page at `http://127.0.0.1:8765/` (pin that instead of the file). A small helper serves it (`brief/clear_server.py`, a launchd job): it listens on your Mac only, answers only the brief page, and needs a random key that changes every day. If it isn't running, `local-ai fix` starts it (the watchdog does too). The first click asks once to let it control Mail. Change the port with `BRIEF_CLEAR_PORT` in `~/.local-ai/settings.env`.

**Switch to a better model.** When the scout finds a winner, the Model check card on the live page has a **Switch** button. It loads the new model in oMLX and checks it answers, backs up `~/.config/opencode/opencode.json`, then points OpenCode (coding) or the brief and scout (chat) at it. **Undo** goes back. Your picks live in `~/.local-ai/models.json` and override the champions in `config/scout.json`; `local-ai setup` follows them too. The same from Terminal: `local-ai models show`, `local-ai models switch code <repo>`, `local-ai models switch both <repo>` (one model for coding and chat, which saves memory), `local-ai models undo code`. Jan picks its model itself: after a chat switch, reopen Jan, refresh your local provider's model list, switch on Tools for the new model and pick it in the chat.

## Memory

Patrick remembers you in two ways, both on your Mac in `~/.local-ai/memory/`:

- **Facts you tell it.** Say "remember that I prefer UK spelling" in Jan or OpenCode and it calls `remember`. A new fact that says nearly the same thing as an old one replaces it, so updated preferences win. Saved facts are added to Jan's instructions and OpenCode's at the next sync, and `recall` finds them straight away. Anything that looks like a password or key is refused.
- **Past conversations.** At 18:00 on weekdays, new and changed Jan threads and OpenCode sessions are imported (text only, no tool output). Ask "what did we decide about the AIOps demo last week?" and it calls `recall`.

| Server | Tools |
|---|---|
| `memory` | `remember`, `recall`, `forget`, `list_memories` |

```sh
local-ai memory import          # import chats now (first run takes a few minutes)
local-ai memory list            # what it remembers, with ids
local-ai memory add Prefers short answers with a recommendation first
local-ai memory forget 12
local-ai memory search AIOps demo
```

Quit and reopen Jan after `local-ai setup` so it loads the memory tools. No fine-tuning is involved; if retrieval ever falls short, a LoRA can come later.

## Security

This repo is public. It holds code and config templates only.

- **No secrets.** Keys, tokens and passwords live in Bitwarden and are fetched at run time with the `bw` CLI into environment variables. `.env.example` lists names only.
- **No personal data.** Profile, memory, RAG documents, email and calendar output, and eval results live in `~/.local-ai/`.
- **Guards:** `.gitignore`, a gitleaks pre-commit hook, and GitHub secret scanning with push protection.
- **Local only.** Every service listens on 127.0.0.1.

One-time setup on a new clone:

```sh
brew install pre-commit gitleaks
pre-commit install
```
