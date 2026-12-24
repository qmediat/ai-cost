# Changelog

All notable changes to `ai-cost` are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.14.0] - 2026-12-24

### Added

- `claude-opus-5-6` ($4 / $20 per 1M input / output tokens; cache writes $5 for 5 minutes, $8 for 1 hour; cache hits
  $0.20) and `claude-sonnet-5-6` ($2 / $10; $2.50, $4; $0.10) are priced
  (https://platform.claude.com/docs/en/about-claude/pricing, read 2026-12-23). Until now their rows were unpriced
  ("no price for anthropic/claude-opus-5-6").
- `gemini-helium` (Gemini 4 family) is priced: $1.50 / $7.50 per 1M input / output tokens, cached input $0.075, flat
  (https://aistudio.google.com/docs/pricing, Standard, read 2026-12-23).
- Two plans are in the price list: `chatgpt-pro-100` (ChatGPT's Pro 100 tier, 100 USD a month) and
  `chatgpt-business-premium` (the ChatGPT Business Premium seat, 125 USD a month per seat, 100 USD billed annually;
  https://help.openai.com/en/articles/8792828, read 2026-12-21). `claude-max-20x` says that claude.com/pricing now
  names it Ultra (10x Pro usage a week), at the same 200 USD.

- `report --session <id> --since session-start [--until <instant>]` starts the window where the session span
  does, a minute before its first turn, read from its transcripts before any other source is collected, so a session cut at an instant no longer needs a
  start of its own; an open start sent as an early date made every source read its whole history. Without one
  `--session` (none, `latest` or `all`), and for a session whose transcripts carry no timestamp, it is refused with
  exit 2. Every other form of `--since`, `--hours` and `--until` is unchanged.
- `subscriptions[]` entries take `from` and `until` (`YYYY-MM-DD`, UTC days, both inclusive, absent = open): a plan is
  charged only for the part of the window inside its days, and one whose days miss the window is not listed. When you
  change a plan, close the old entry with `until` and add the new one with `from`: until now the new fee was charged in
  reports of the past too. `doctor` shows the days, and "no subscription covers" counts only the plans paid for on a
  day of the 24 hours it reads. An entry without dates is charged as before.

### Changed

- From 2027-01-12 every Gemini 4 row — `gemini-4-neon` ($3.75 per 1M written input tokens), `gemini-4-carbon` and
  `gemini-4-argon` ($5.00), `gemini-4-hydrogen` and `gemini-helium` ($1.875) — prices a cache write at 1.25x the base
  input rate: Google bills cache writes on all Gemini 4 models at that rate from that day, and implicit caching writes
  the context of every request of at least 4,096 input tokens by default (https://aistudio.google.com/docs/caching,
  read 2026-12-23). A usage row whose input (cached included) reaches 4,096 tokens has its uncached input priced at
  the write rate; a smaller one stays at the input rate. A row is one model call where its source records calls. The
  API reports no count of written tokens, so within such a row every uncached token is counted as written: an upper
  bound — the part of a request Google does not write is billed at 1.0x, and a row of several calls is priced as one
  request. The rows' input, cached input and output rates stay the page's, so `prices check` goes on confirming them;
  usage up to 2027-01-11 keeps today's prices; Gemini 3 and earlier are unchanged (docs/LIMITS.md).
- A token-tier price row (or its dated block) takes `written_input` and `written_min_input` together: the rate of a
  cache write and the smallest request the vendor writes (docs/CONFIGURATION.md). One without the other is refused.
- `prices check` no longer lists `gemini-4-caching-pricing-changes` (a link anchor on Google's page), `grok-4` (no
  model id: xAI lists only `grok-4.x` ids, and its page writes `grok-4.20` with a line-break tag inside it),
  `qwen4-max` (no published price yet) and `qwen4-open-source` (a heading anchor on Alibaba's page) as new models: they
  are under their provider's `no_row`, each with its reason in the provider's `notes`.

### Fixed

- The price book records the check of every vendor page of 2026-12-24 (`checked_at`): `doctor` no longer says on the
  first day that the prices are 23 days old, a warning no command could clear.

- `prices check` confirms `gemini-3.1-pro-preview` again. A cell of an HTML table in a markdown twin lost its text from
  a `<=` up to the next `>` (`$2.00, prompts <= 200k tokens $4.00, prompts > 200k` read as `$2.00, prompts 200k`), so
  the long-context rates were missing and the check said `!!`; such a cell is read as written now. An amount billed per
  hour (`$4.50 / 1,000,000 tokens per hour`, a storage price) is no longer read as one of a model's rates. No other
  model's result changed on any vendor's page (every vendor measured before and after on the pages read 2026-12-24).

## [2.13.3] - 2026-12-13

### Added

- `gpt-6.3-astra` ($8 / $40 per 1M input / output tokens, cached input $0.40; API since 2026-12-11), `gpt-6.2-astra`
  (the same rates) and `gpt-6.2-sol` ($2 / $10, cached input $0.10) are priced
  (https://developers.openai.com/api/docs/pricing, Standard table, read 2026-12-13). Until now their rows were
  unpriced. The long-context column (over 272K input tokens) stays out of the rows, as for every Codex row.

### Changed

- `gpt-5.6-sol` is priced at its list rate, $5 / $30 per 1M input / output tokens, cached input $0.50, from
  2026-12-01: the promotional rate of $4 / $20 ended on 2026-11-30 and still prices the usage up to that day
  (https://developers.openai.com/api/docs/pricing, read 2026-12-13).
- The seven `-healthcare` domain variants the pricing page now lists (`gpt-6-astra-healthcare` and the others) are kept
  out of the price book like the `cyber`, `rosalind` and `law` ones, so `prices check` no longer lists them as new.

## [2.13.2] - 2026-12-08

### Fixed

- Amounts and every other computed fraction (percentages, hours) in every JSON output (`report --format json`, the
  daily `index.json` and `global.json`, `monitor` and its history, `reconcile.jsonl`, `price --format json`) are numbers
  of at most nine decimals, half-even, as the usage report states amounts: no more `"api_usd": 17.361805999999998`, and
  no `-0.0`. The prices read from the price files are written as they are. Each number is rounded on its own, so a
  documented sum of parts holds to within one unit of the ninth decimal per part; a figure a caller supplies that
  reaches a JSON output (`rows[].cost_reported`, `price --cost`, `reconcile --usd`, `prices check`) is rounded too (the
  usage log is never rewritten). The rounding runs in its own decimal context, so the precision and traps of an
  application that embeds ai-cost do not reach it, and a float subclass or float-mixin enum is written as its value.
  `reconcile` decides the tolerance on the same nine-decimal amounts it stores, so `doctor` reads back the verdict the
  run gave.

## [2.13.1] - 2026-12-08

### Added

- `gemini-4-neon` (Gemini 4 Neon, GA 2026-11-18) is priced: $3.00 / $15.00 per 1M input / output tokens, cached input
  $0.15, flat (https://aistudio.google.com/docs/pricing, read 2026-12-08). Until now its rows were unpriced. The
  Google notes also say that `gemini-4-argon` is served by `gemini-4-carbon` from 2026-12-15, at the $4 / $20 its own
  row already carries.

### Changed

- `doctor` no longer reports a dated price row as a problem once its `next` block is in force: the line reads
  `price valid until <date> — superseded by the block from <date>` and is information (the expired block stays, it
  prices the days before the switch). A row that has expired with no `next` block in force is still a problem.
- Google's price registry read on 2026-12-01 (`checked_at`) against https://aistudio.google.com/docs/pricing:
  `gemini-4-argon` and `gemini-4-carbon` $4 / $20 (cached 0.20) and `gemini-3.8-flash` $0.75 / $3.75 (cached 0.075,
  $1.50 / $7.50 from 2027-01-01) match their `next` blocks. The `next` blocks of `gemini-2.5-pro` (routed to
  `gemini-3.8-flash`) and `gemini-2.5-flash` (routed to `gemini-3.5-flash-lite`, $0.30 / $2.50) come from
  https://aistudio.google.com/docs/deprecations: the pricing page does not list the two retired ids.

## [2.13.0] - 2026-11-19

### Added

- A plugin may place its rows for a per-project report: a `Placer` (`Plugin.placers`) names, per row, the directory
  the row's work belongs to, and `--project` keeps the row when that directory lies under the project — a CLI run
  from a throw-away copy of the checkout is then counted in its project's report. The row itself is not changed; a
  placer that fails costs only its own placements, with one warning (ADR-0011).

## [2.12.1] - 2026-11-18

### Fixed

- `ai-cost prices check` reads a vendor's answer whole or not at all, and a vendor it could not read loses nothing it
  knew. A page cut off mid-read — a chunked body that ended early, or one shorter than its declared `Content-Length`,
  which was read as the whole page — is `fetch-failed IncompleteRead`, never a traceback that stopped the check (the
  scheduled job exited 1). The markdown twin (`<url>.md`) counts as absent only when the vendor answers 404 or 410;
  any other failure of the twin is `fetch-failed twin …`, where it used to read as "no twin" and gave false `changed?`
  and not-found lines. The saved check keeps an unread vendor's previous models, new ids and drift, its status naming
  the failed read and when the kept entry was read (`read_at` in `prices-check.json`), so reports go on saying the
  drift; the vendor is read again at the next due check. `prices check --providers a,b` keeps every other vendor as
  saved, where it erased them and their drift, and no longer moves the saved check time the next scheduled check
  counts from: only a check of every vendor does — nor does `prices update` write its `checked_at` into the user
  prices file then (the run says so in its last line; `doctor` says there is no check of every vendor yet and names
  the newest read, and names every kept entry with the time it was read). A kept vendor is named by one closing line
  of the run. A page longer than the 2 000 000 bytes the check reads is `fetch-failed PageTooLarge`, never a page
  read up to its cap and matched as whole; an unknown `--providers` name is a usage error (exit 2). The xAI and
  Alibaba bill readers use the same body reader and the same list of failures; an Alibaba error body cut off costs
  that one day, not the days already read.
- `ai-cost prices check` reads a table that names its models in its header row by its columns: each model's prices
  are the cells under its own name. DeepSeek's pricing page is such a table (one row per price, one cell per model):
  `deepseek-flash` read the Search API's $0.75 from the next section as its price (`changed?`), and `deepseek-v4-pro`
  was `confirmed` only because its reading took both models' prices. Both are now confirmed by their own six prices,
  from the markdown twin and from the page alone — an HTML table reaches the matcher as the same markdown table, a
  cell spanning columns repeated in each as the twin writes it, a cell spanning rows holding its place. The per-vendor
  "page in columns" rule that read 900 characters after a DeepSeek name is gone: no vendor's other result changed
  (every vendor's page measured before and after).
- The column reading reads what a table shows: a header cell's link text, an html tag and a footnote mark
  (`deepseek-flash<sup>1</sup>`) are read as the name; a caption row above the row that names the models is not the
  header; a table's rows are its lines, so a short row keeps its empty cells instead of ending the table; an HTML
  cell's `&#124;` stays in its cell; a column takes its place in the page as a row does — an earlier table no longer
  decides over an earlier row; and a column with no amount in a pricing table is `not-found`, never the figures of the
  rows around it (a table with no amount at all, such as a features table, decides nothing). An HTML table inside a
  markdown twin — its spans in any spelling, `rowSpan={2}` included — and one inside a layout table are read as the
  page's own table.
- `ai-cost selftest` hands each test's `tmp_path` out resolved, as pytest does: on macOS the temp root sits
  under a symlink, and a test comparing a resolved path saw the unresolved one only in the selftest.

## [2.12.0] - 2026-11-16

### Added

- Embed ai-cost in an app (`docs/EMBED.md`). From Python, `ai_cost.api`: `Engine(Instance(DIR))` with
  `record`, `price`, `report`, `report_json`, `doctor` and `import_usage`, and the types `Call`, `Period`, `Price`,
  `UsageImport`, `SkipClass` and `ApiError`. From any other language, the same through the command: the global
  `--instance DIR` (or `AI_COST_INSTANCE`) for `report`, `log`, `price`, `doctor`, `monitor` and `import usage`, and
  the new commands `price` and `instance init DIR`. An instance reads only its own directory: its calls in monthly
  files `usage/YYYY-MM.jsonl` (a report reads the months it covers; an `event_id` counts once across them), its
  config and its prices — no coding-CLI file, plugin, account report or environment variable unless the app asks
  for it (`--read-clis`, `--plugin`, `--outside-log`). A line of 4096 bytes or more is refused there.
- Labels: a usage-log line's `labels` (`--label NAME=VALUE`, `labels=` of `record()`), filtered exactly by
  `report --where` and grouped by `report --by` (one line per value, then `(no <label>)`). A filtered report covers
  its usage rows only: the real group holds their cash, no plan share; work items, estimates, the GitHub usage report
  and the provider reports are left out, each said. A `labels` key of another shape in an existing log is ignored,
  the line counted, one warning per file.
- `ai-cost collect HOST:PATH … --into DIR`: pulls the usage log of an app instance on another machine over ssh
  (`BatchMode`, `--timeout` for the connect, `AI_COST_SSH` for another executable) into one file per instance, written
  atomically, to list under `usage_logs`. A failed host — a `usage/` it cannot read, a `usage/` that is a link, a
  month entry that is a link or not a regular file — keeps its previous file and makes the exit 1; nothing is skipped
  silently. A pull with fewer bytes than the file is refused the same way (delete the file to accept it). A linked
  instance root is followed; `AI_COST_OFFLINE=1` refuses the command.
- `ai-cost --instance DIR import usage FILE|-` (Python: `Engine.import_usage(lines)`): an app that cannot write into
  its instance prints one usage line per call into its log stream, and the operator's side feeds the stream here.
  Each line is validated and written as `record` writes a call, in the month of its own time, each `event_id` once:
  a stream fed twice adds nothing. A usage line is read whole or behind a log prefix (`journalctl`,
  `kubectl logs --timestamps`). The stream's other lines, an app's own JSON records included, are counted as
  `not a usage line` (exit 0). A usage line without an `event_id`, one `record` would refuse, a torn one or one over
  the limit is skipped and counted by class, with its first line as the example (exit 1). A stream without a single
  usage line says so; an instance config that does not parse, or a read that fails midway, is exit 2.

### Changed

- `ai-cost log` and `record()` append each line in one `write` through a descriptor opened for appending, and start
  it with a newline when the file does not end with one (another writer's line was cut short), so a line is never
  glued to a cut one before it — save a cut made between the check and the write. A line shorter than 4096 bytes is
  written whole; a longer one is written but not guaranteed whole. A short or failed write is an error; nothing more
  is written.
- Every price day (a price's announced change, a rolling alias's window) is the UTC day, like the tariff hour.
- DeepSeek's peak hours are read in UTC whatever the offset of a time handed to the pricing.

### Fixed

- A usage-log line whose `at` is `true` or `false` is a counted skip, no longer a time in 1970.

### Development only

- The command's code is split by responsibility, moved unchanged: the doctor, the budget monitor, the scheduled jobs,
  the report header's warnings and the report assembly each have a module of their own.

## [2.11.2] - 2026-11-15

### Changed

- The README says what the tool is for any project: it reads the coding CLIs' files and the calls your own app
  reports, and needs no Claude Code. `AGENTS.md` gains "Add it to a project": install, where the usage log is, how an
  app writes its line, how projects are told apart, the budget check for CI.

### Development only

- `scripts/check_addresses.py` fails when any address-shaped text (a domain with a last label of two or more letters)
  in the repository is outside `qmediat.io`, GitHub's no-reply addresses, the `example.*` domains or an exact
  per-file allowlist entry, with no shape exempt; CI checks the tracked files, and a release reads every file it
  exports or publishes and refuses while one stands.

A documentation and tooling release: the program behaves as 2.11.0 does.

## [2.11.1] - 2026-11-15

### Changed

- The README is one screen: install, run, what is supported and where to read on. The reference it held moved, unchanged
  in substance, to `docs/`: `COMMANDS.md` (every command, the window, one session, exit codes), `ANSWERS.md` (real,
  API-only, vendor; a sample; attribution), `SOURCES.md`, `CONFIGURATION.md`, `USAGE-LOG.md` (the usage log and
  plugins), `JSON.md`, `LIMITS.md`, `DEVELOPMENT.md` and `TRADEMARKS.md`; per project, per day, reconcile and the
  provider day reports stay in `SETUP.md`, which now links the reference files instead of repeating them.
- `AGENTS.md`: what an AI agent runs to operate the tool and to work on the code, where things are, the rules
  (`CLAUDE.md` imports it).
- The README's "Supports" list (what it reads, what it prices, where it runs) under `## Supports · version X.Y.Z`;
  `scripts/check_supports.py` fails when that version, or `__version__` in the code, differs from the `[project]`
  version of `pyproject.toml`, in CI and before a release.

A documentation release: the program behaves as 2.11.0 does.

## [2.11.0] - 2026-11-14

### Added

- `prices check` names the models a vendor's page lists that the price book has no row for (`new <id>` lines and a
  closing count, under `--quiet` too; `doctor` repeats them from the last check, less those priced since). Each
  provider section of `prices.json` says how the vendor writes a model: `model_ids` (one regex), or — where the page
  names models, not ids — `model_names` with `model_name_id` (`Claude Mythos 5.2` → `claude-mythos-5-2`). `no_row`
  (regexes) lists the ids that need no row: audio / image / embedding ids, retired families, another name of a priced
  model; a user file's `no_row` adds to the shipped list. An id the pricer already resolves to a row (a `-preview`
  twin, a dated snapshot) is priced, never new.
- New rows, read on the vendors' pages 2026-11-14: `claude-fable-5-2` and `claude-mythos-5-2` (8 / 40 USD per 1M,
  cache writes 10 / 16, reads 0.20), `claude-mythos-5`, `claude-opus-4-5`, `claude-sonnet-4-5`; `gpt-6.1-sol` (2 / 10,
  cached 0.10), `gpt-6.1-terra` (1 / 5, cached 0.05), `gpt-6-sol` (2 / 10, cached 0.20), `gpt-6-luna` (0.10 / 0.50,
  cached 0.01), `gpt-5.3-codex` (1.75 / 14, cached 0.175); `gemini-4-hydrogen` (1.50 / 7.50, cached 0.075),
  `gemini-4-carbon` (2 / 10, cached 0.10 through 2026-11-30; 4 / 20, cached 0.20 from 2026-12-01); `grok-4.5` and
  `grok-4.3` with their ≥ 200k tiers; `mimo-v2.6-flash` (0.14 / 0.28, cache hits 0.0028); `qwen3.7-max` (2.5 / 7.5).

### Changed

- The drift check reads a page's markdown twin (`<url>.md`) beside the page, and the twin decides for every model it
  prices. Google's pricing page answers a script shell to a plain request, so since the page moved no Google row could
  be confirmed; OpenAI's and xAI's twins carry the rows their HTML leaves out. On 2026-11-14 every row of every vendor
  is confirmed or absent from its page (three retired Gemini ids).
- **One row decides.** A model's price is confirmed by its FIRST row with amounts — its id first, then its aliases,
  then its display name, each in page order — and by nothing else; until now any row after any mention of the model
  that carried the expected figures confirmed it, so a price that halved or doubled came back `confirmed` wherever the
  page also printed a batch (0.5x), fast (2x) or long-prompt table. Measured on the live pages: of 55 confirmed rows,
  a book at 0.5x or 2x is confirmed for none — except four Google rows whose section prints the announced next rate
  beside today's.
- What decides which row is first: the markdown twin when it prices the model (a row with amounts, or a row excluded
  as another tier), else the page; a table under a Batch / Flex / Fast / Ultrafast / Priority heading, tab or tab
  label, and a row the vendor labels as its long-prompt tier (`grok-4.7 (≥ 200k prompt tokens)`), are never the
  standard row; an HTML heading is kept as such a marker.
- Where a row ends before its first amount: at a priced model's name and at anything the vendor's `model_ids` /
  `model_names` match (a model, priced or not) — never at the family name in a sentence, a model named as a markdown
  link, a notice box (`{% callout %}`) or the model's own dated snapshot (`gemini-2.5-flash` and `gemini-2.5-pro` are
  read again). After the first amount any model name ends the row, as before. A model's own long-prompt row continues
  its row where the vendor's page is what confirms those rates (`Claude Haiku 5.5 (for prompts over 100,000 tokens)`).
- A model's row is read up to 900 characters after its name (was 600): Gemini 4 Hydrogen's table starts further from
  its heading than the old span reached.

### Known

- A single rate that moves inside the deciding row can still be confirmed where that row prints the same figure
  twice: OpenAI's long-context columns (2x input and cached input, 1.5x output) and Google's announced next rates sit
  in the standard row. On a page laid out in columns (DeepSeek) the "row" is the block of both models. Which region's
  row is first (Alibaba: International) is the page's order, not a marker.

## [2.10.1] - 2026-11-07

### Changed

- Google's price registry read against the pricing and deprecations pages on 2026-11-07 (`checked_at`): `gemini-2.5-pro`
  and `gemini-2.5-flash` shut down on 2026-12-01 and their API requests route to `gemini-3.8-flash` and
  `gemini-3.5-flash-lite` — from that day their rows carry the rates of the model that answers them (2.5-pro's > 200k
  tier ends with it; 3.8-flash's rise to 1.5 / 7.5 / 0.15 USD per 1M on 2027-01-01 follows as a nested `next`), so a
  request sent to a retired id is priced as Google bills it, never left unpriced or at the old rate. A `next` block may
  itself carry a `next`: the chain is walked to the rate in force on the row's day.
- The Google source URL is the page that serves now (`aistudio.google.com/docs/pricing`; the old `ai.google.dev` address
  answers 301 to it), so the drift check reads the page instead of the redirect. `gemini-3.7-flash`'s endpoint routes to
  3.8-flash at the same rates (noted, no row change).

## [2.10.0] - 2026-10-20

### Added

- Xiaomi MiMo (provider `xiaomi`, pay-as-you-go overseas, USD): `mimo-v2.6-pro` (0.435 / 0.87 USD per 1M input /
  output, cache hits 0.0036) and `mimo-v2.6-pro-ultraspeed` (4.35 / 8.70, cache hits 0.036), read on the pricing page
  2026-10-19 (cache writes free for a limited time). A usage-log line for MiMo carries `provider: xiaomi` with
  OpenAI-style counters (`input` / `cached_input` / `output`).
- `prices check` confirms Xiaomi's cache-hit rate too: the pricing page lists it in the model's row.
- Google: `gemini-4-argon` priced (2/10 USD per 1M through 2026-11-30, 4/20 from 2026-12-01, cached 0.10 → 0.20;
  flat, no long-prompt tier).
- Google: the Flash lines the key serves, Standard tier, read on the pricing page 2026-10-16 — `gemini-3.6-flash`
  (0.75/3.75 USD per 1M through 2026-12-31, 1.50/7.50 from 2027-01-01, cached 0.075 → 0.15), `gemini-3.5-flash-lite`
  (0.30/2.50, cached 0.03), `gemini-3.1-flash-lite` (0.25/1.50, cached 0.025; a `-preview` id takes this row),
  `gemini-2.5-flash` (0.30/2.50, cached 0.03) and `gemini-2.5-flash-lite` (0.10/0.40, cached 0.01); and
  `gemini-3.5-flash` (1.50/9.00, cached 0.15), listed on the page on 2026-08-03 at these rates and not since
  (`prices check` shows it `??`, as it does 3.7 Flash); and `gemini-3-pro-preview` (2/12, cached 0.20; > 200k 4/18,
  cached 0.40), no longer on the page on 2026-10-16, at its last documented price (2.00/12.00 in a 2026-05-08
  snapshot, 3.1 Pro Preview's same per-token tier). Before, one run naming any of them aborted the report (exit 5,
  `no price for google/<id> and no reported cost`) unless `--unpriced skip` left it out.
- Anthropic: `claude-opus-5-5` (4 / 5 / 8 / 0.20 / 20 USD per 1M: input / cache write 5m / 1h / cache read / output),
  `claude-sonnet-5-5` (2 / 2.50 / 4 / 0.10 / 10) and `claude-haiku-5-5` (0.10 / 0.125 / 0.20 / 0.01 / 0.50 up to
  100 000 prompt tokens, 0.50 / 0.625 / 1 / 0.05 / 2.50 above), read on the pricing page 2026-10-16. Until now the
  prefix rule priced Opus 5.5 at Opus 5's 5 / 25 — 25 % above its 4 / 20 — in the API-equivalent figures, and Sonnet
  5.5 at Sonnet 5's rates.

### Changed

- A price row's `aliases` price a usage row that names one, by the day the row was made. An alias is a bare id (any
  day) or `{"id": …, "from": "YYYY-MM-DD"}` / `{"id": …, "until": "YYYY-MM-DD"}` (both ends inclusive);
  `PriceBook.entry(provider, model, at)` looks up the row's own id, then the row whose alias window holds the usage
  row's day (outside every window: unpriced; a row without a time takes an alias only one row names), then the
  same-model rule below; the lookup never reads the clock, and `at` is required. `ai-cost log` (and `log.record`)
  checks a line against the day it is stamped with (`--at`, else now) — the day the reader prices it by. Google's
  rolling aliases as measured (the `modelVersion` of a call): `gemini-pro-latest` → `gemini-2.5-pro` from
  2026-05-11 (its first measurement; earlier days are unpriced) through 2026-10-15 and → `gemini-3.1-pro-preview` from 2026-10-16; `gemini-flash-latest` →
  `gemini-3.8-flash` and `gemini-flash-lite-latest` → `gemini-3.5-flash-lite` from 2026-10-16 (no earlier
  measurement: an earlier row naming them stays unpriced). Before, one run naming an alias aborted the report (exit
  5) unless `--unpriced skip`. `prices check` reads every alias of a row as a name the page may use.
  At load, one alias on overlapping days in two rows of a provider, and an alias equal to a row id, are configuration
  errors naming the provider, the alias and the rows; a user override of the aliased row itself replaces it.
- A long-context tier is decided by the request's whole prompt (`pricing.prompt_length`): Google's reported prompt
  total, else input plus cache reads and writes — Anthropic counts cached tokens toward the prompt length, so a Haiku
  5.5 request of 20 000 input + 130 000 cache read is priced at its > 100 000 tier (before: by the 20 000 alone).
  Where the tier starts is a fact of the row: strictly over its threshold by default, as Google and Anthropic say
  ("> 200k", "over 100,000" — a prompt of exactly the threshold is billed at the base tier), and from the threshold
  itself where the row's `long` block says `"inclusive": true` — set on the xAI rows ("≥ 200k") and the Alibaba rows
  (the "256K–1M" tier). The standalone skill's Google rule says the same. The cache-read share an attribution line reports
  (`usd_context`) uses the rates of the tier the request was billed at (`pricing.rates_for`), not the base tier's.
  `prices check` confirms a long tier's cache read and write rates too.
- The prefix rule prices only a served id of the SAME model, a closed set of shapes after the row id: `-preview`,
  `-preview-<date>`, `-exp`, `-exp-<date>`, `-latest`, `-<date>` (`YYYYMMDD`, `YYYY-MM-DD`, `MM-YYYY`; after
  `-preview` / `-exp` also `MM-DD`, as in `gemini-2.5-pro-preview-05-06`), then the endpoint `-customtools`
  (`gemini-3.1-pro-preview-customtools`, listed under its model's row), then optionally a bracket (`claude-opus-5-5[1m]`, the 1M window at the model's rate). Any other id that starts with a row
  id — `gemini-2.5-flash-preview-tts`, `gemini-2.5-flash-image`, `…-native-audio-…`, `…-live`,
  `gemini-3.8-flash-lite-x` — is another model: unpriced and listed, never a neighbour's (text) rate. The drift
  check reads the same rule (`config.SAME_MODEL_TAIL`): in a row's header only such a name is the model's own, so a
  TTS id printed after a model's display name ends its row instead of lending it the TTS figures.
- Development only: ruff also refuses an empty or over-broad `pytest.raises`, an always-failing assert and a blanket
  `noqa` (`PT010`, `PT011`, `PT012`, `PT015`, `PGH004`); the suite had none. Nothing in the published package changes.

### Fixed

- A usage-log line of `alibaba` (and now `xiaomi`) naming another family's counter — `cache_read`, `cache_write_*` —
  was accepted and those tokens priced at zero; both OpenAI-compatible providers now read `input` / `cached_input` /
  `output` only, and such a line is a counted skip (`would not be priced`), as it is for every other provider.

## [2.9.0] - 2026-10-06

### Added

- A source may return estimates beside its rows (`Collected.estimates`, `Estimate`; ADR-0010): an amount a budget
  counts for a run nobody measured. It enters no sum — not real, API-only, per model, attribution or summary — and is
  shown in a cell of its own directly under the first cost table ("Estimated, not measured (…): N run(s), X USD — …;
  in no sum of this report") and in the JSON report as `estimates` (`shown`, `left_out`, `shown_usd`,
  `left_out_usd`). A session report shows the estimates of runs it launched and counts every other one in a header
  line with its amount. A report without an estimate is unchanged, byte for byte.
  An estimate is tied to no project: a per-project report (`--project`, a report run in a project, each project's
  file of `daily`) shows none and counts them in one header line with their amount. An estimate with a wrong field (an
  amount that is not a finite `Decimal` not below zero, a time without a zone, a provider that is not a `Provider`)
  costs its source, named in the warnings, never the report.

## [2.8.0] - 2026-10-01

### Fixed

- `ai-cost selftest` passes again: one test asked pytest for `capsys`, which the shipped runner does not provide (it
  provides `tmp_path` only); a test now fails in CI when a shipped test takes any other fixture.
- An aborted Grok Build turn (every counter 0, no model id: `unknown`) reports its cost as exactly 0, so it needs no
  price: it was listed as an unpriced row to add to prices.json. The pricer is unchanged — a row of any other source
  that counts nothing and has no price still fails loud (exit 5).

### Added

- A "Per model" table in every report that has the API group: one row per model with its records, calls and tokens,
  the cash the real group counts on it split by how it was paid (`plan`, `metered beyond the plan`, `API key`, `billed`, `untracked`, `settled on another row`, `unknown`) and what the amount rests on (`list price`, `reported`, `ledger`, `usage report`, `provider report`, `no amount`),
  beside its list price (marked when the model has none and the figure is the one the tool reported). JSON: `models[]` with `payments[]`. A subscription fee is never split across models.
- Each attribution model says how its cash was paid, by the same rule as the per-model table (JSON
  `attribution.lines[].models[].payments[]`); every payment carries `text`, the cell as the table prints it.
- The GitHub usage report's amounts per repository and UTC day for every day the window touches (JSON
  `github_bill.repositories[]`, exact text, `final` false while the day may still grow): a repository's day is the
  report's own line sum, never split further.

- Each attribution line of the JSON report lists its models (`attribution.lines[].models[]`: provider, model, calls,
  model calls, tokens, list-price USD and the cash the real group counts on that model's own rows, a ledger's
  settlement included), so a label — a PR, a branch, a workspace — reads as a per-model table. Plan-covered usage
  shows 0 cash; its fee stays a subscription share of the label.
- Usage-log lines can say who launched the work: `origin_session`, `origin_repo` (`owner/name`), `origin_pr` (a positive
  number, only with a repository) and `run_id`. `ai-cost log` takes `--origin-session`, `--origin-repo`, `--origin-pr`
  and `--run-id`, `record()` takes the same keys, and one validator serves the writer and the reader (ADR-0005
  amended). A malformed origin keeps the line's usage and is one counted warning per file; a report reads the
  lines as before.

### Changed

- `prices check` reads a model's own row: its name as a whole word (`Claude Fable 5` is no longer found inside
  `Claude Fable 5.1`), up to the next model name the page shows — a display name or an id, whichever form the page
  uses; the model's other names (its id after its display name, an endpoint such as `…-customtools`) do not end it
  in the row's header, before its first amount (after one, the model's own id starts its next row) —
  600 characters at most; a page in columns (DeepSeek) keeps the span. A neighbour's figures no longer confirm a model
  whose price changed, and one figure answers one rate (two equal rates need it twice; a figure the input/output pair
  took never answers a rate listed apart, as grok-4.20's output and long input share 2.5). On DeepSeek's column page a
  changed figure equal to the other model's is not noticed (today the two share none), and a name that extends the
  model's own with a word in its row's header (an endpoint, `…-customtools`) is read as the model's. A limit, said: a model is
  confirmed by any of its rows, so a page that still shows the old figures in another of the model's rows (an example,
  a second table) hides a change in the first — a rule that flagged such a pair would flag gpt-6-astra today, whose
  batch and flex tables share figures with its standard row.
- `prices check` confirms a model's cache and long-context rates too where the vendor lists them in the model's row
  (Anthropic, Google, OpenAI — measured on the live pages 2026-09-30): there a changed one is `changed?`, and the line
  names what the row lacks (`not in its row: cache_read 1`). Alibaba and xAI list them apart or not at all: a rate the
  confirming row does not show is named on a `~` line (`listed apart from its row: cached_input 0.015`), never a
  failed check; `--quiet` prints only what changed or vanished, and `doctor` names those rates from the last check.
  The state file keeps both lists. A `!!` line names what the model's nearest row lacks (the fewest missing amounts).
  `prices update` writes a pair read from a row of exactly two amounts only where the check expected a pair (a vendor
  whose row holds cache rates is a hand edit). Two limits, said: a row showing one figure twice (Alibaba's non-thinking
  and thinking output) confirms while either still shows it, and a page listing a model only under a dated snapshot id
  (`qwen3.7-plus-2026-05-26`) does not name the plain id (today every vendor prints both).

- The tables' "Runs" column is "Records": it counts the records a source gave (a Codex row aggregates a session's
  model and day, a Grok row can hold several model calls), never runs.

- `report --session <id>` counts what that session launched, not what happened while it ran (ADR-0009). Every row
  carries the session that launched it (a transcript's id, a usage-log line's `origin_session`, a plugin's stamp); the
  report keeps the rows stamped with the session, from every project, collected up to a day after its last turn.
  The header counts the rows of other sessions and the rows without a stamp in the session's span, and the unstamped
  ones are listed under the report, never summed. No subscription fee is allocated to a session, and the sources' work
  items give it no vendor quote (`--items` does). A prefix naming two transcripts, a subagent transcript,
  `--github`, `--project` or `--all-projects` with `--session`, and a session without a transcript or dates are
  usage errors. `latest` and `all` keep their period meaning.
- A repeated usage-log event keeps its copy that carries a session stamp; a copy stamped for another session is
  counted as a conflict.

## [2.7.1] - 2026-09-27

### Changed

- An amount converted from another currency (Google's billing export in PLN) is rounded half-even to nine decimals,
  the precision the GitHub usage report states its amounts in, instead of a 28-digit quotient. The rate line beside
  the day and the section's text say so.
- The untracked row and the provider section say what the difference is. A provider's report covers the whole account
  (every machine, key and project), while `ai-cost` reads this machine's records: the row's note is
  `provider report − this machine's records`.

### Fixed

- A payment below zero (a credit) keeps its sign in the per-model table and in `payments[].text`; only an amount between
  zero and half a cent reads `< 0.01`.
- A local sum of no rows shows as `0`, not as eighteen zeros.
- A request line is printed only for a provider that states request counts (DeepSeek), and only when either side
  counted something: no more "provider 0 request(s), local 0". A DeepSeek day that billed nothing still faces the
  requests this machine recorded; an xAI or Google day never claims a count the provider did not state (JSON
  `requests` is `null` there, `counts_requests` says which).
- A rate line is printed only for a day whose usage lines were converted, never for one where only an excluded line
  (another service) was.

## [2.7.0] - 2026-09-26

### Added

- **Provider day reports** (ADR-0008). A provider's own report of what the account was billed per day is compared
  with the local records of the same interval.
  - A positive difference is one `untracked` row per day: the provider's gross minus the local API price in the
    API-only group, the net minus the local cash in the real group. A row of unknown billing is therefore never
    counted twice.
  - A negative difference is a header warning and books nothing.
  - Only whole, closed days of an account view are compared. A day the window cuts, a day the provider may still add
    to, a day in a currency without the provider's own rate, or a day whose cash sits on a ledger or settled row is
    listed with its exact amounts, never apportioned.
  - The "Provider report" section (JSON `provider_reports`, amounts as text) shows every day with both local amounts,
    both differences and the provider's request count beside the local one. Monitor entries name the days they left
    out.
- `providers.<name>.report` names the source; nothing is read without it. `doctor` prints one line per source: the
  newest closed day and the capture of the newest import. It also hints the setting for a provider the machine uses
  without one.
- `ai-cost import deepseek <export>`: DeepSeek's usage export (the ZIP of `cost-*.csv` and `amount-*.csv`, or the two
  files with `--captured`) becomes its day report.
  - The import refuses an export that does not add up: two accounts, a duplicated row, a cost its priced amounts do
    not make (both directions), an unknown column or counter, or an export older than the days already stored.
  - The store keeps amounts, counters and times, never the account id, a key or a key's name.
  - Each day keeps the interval the export states, so a daylight-saving change (a 23 h or 25 h day) imports as it is.
    The time between two days with usage is a zero interval.
  - A later import replaces every stored day its days touch, so days never overlap. One import runs at a time (a lock
    file beside the store; a lock whose process is gone is taken over on POSIX), and the store is replaced through a
    file of its own, removed when the write fails.
  - A row of the wrong length, a missing file, or a capture time before the export's own range is refused with that
    reason.
  - A stored day that cannot be read is said as an unreadable span; the other days still count, and an import into
    such a store writes nothing.

- The live provider day readers, each optional, keys from the environment only:
  - **xAI**: the Management API, per UTC day and line of the team.
  - **Google**: the Cloud Billing export in BigQuery through `bq`. Exact `NUMERIC` sums per UTC day, converted by each
    line's own `currency_conversion_rate`, which the report shows beside the day. The configured services' `regular`
    lines count; taxes and other services are listed.
  - **Alibaba**: BSS `DescribeInstanceBill` per UTC+8 billing date, signed with ACS3-HMAC-SHA256 in the standard
    library; final after 12:00 UTC+8 on the 4th of the next month. A line in another currency than USD names it; a
    day whose usage is billed in several currencies is not summed but said as unreadable, naming them.

  A failed source is an unreadable span; an offline one is said as information. A window that holds no whole
  provider day asks nothing. An Alibaba day (UTC+8) never fits a UTC `daily` file, nor does a DeepSeek import taken
  in another zone.
- `daily` records the providers whose day was not final (`providers_pending`: still open, not read, or not asked; a
  failed xAI or Google read included). It reads those days again for 7 days. A written day is kept only when the new
  report cannot read a provider day it compared; a day read but not compared for a local reason replaces it, and a
  provider that had nothing never holds back what the others add.

### Changed

- The real group's rule for one row is one function (`row_cash`), shared by the real group and the comparison.
- `reconcile` leaves the untracked rows out of the local count: the command still shows the gap it exists to show.
- The subscription split of `--attribute` gives the untracked rows no weight.

## [2.6.0] - 2026-09-26

### Changed

- **A Copilot code review has no price.** Since 2026-06-01 GitHub bills Copilot in AI credits (0.01 USD each) and does
  not disclose the review model: every review consumes its own number of credits. The constant 13 × 0.04 USD = 0.52
  USD a review (the old premium-request rule) is gone from the price list, the price check and the pricing; a
  Copilot review row is a count. The amounts come from the account's usage report (below).
- `providers.github.copilot_plan_exhausted` is no longer read; a config that still sets it gets a header warning and
  a `doctor` problem naming `providers.github.bill`.
- Actions minutes of `--github`: a run without `/timing` shows its elapsed time under `elapsed` and is never priced
  (it is not what GitHub bills); a runner the price list does not name is not priced at the Linux rate any more.

### Added

- **`providers.github.bill`** — `{"scope": "organization" | "user", "name": "<account>"}`: every report reads the
  account's usage report through `gh` (`…/settings/billing/usage`, one call per month the window touches, nothing
  kept on disk) and prices GitHub from it: Copilot credits (API-only = gross, real = net) and seats (a subscription
  share, replacing a configured plan whose seats it bills, `copilot-business` for "Copilot Business"), and the
  Actions of the repositories named with `--github`. Only the UTC days that lie whole inside the window and have
  ended enter the totals; the others are listed with their exact amounts, never prorated. With `bill` set, every
  other GitHub row of a month whose report was read (a count, a plugin's row, a logged charge) is settled by it, so
  nothing is booked twice; a month that could not be read settles nothing (a failed read never zeroes an amount). An
  enterprise is refused: its report leaves out the usage assigned to cost centers — name the organization.
- `--github` Actions minutes are one row per repository and UTC day of the runs' start (the usage report bills per
  day), no longer one row for the whole window.
- The report's **"GitHub usage report"** section and JSON `github_bill`: the report's own figures, exact (amounts as
  text in JSON) — the counted subtotals per product / SKU / unit, what is left out, the days outside the totals, the
  months not read and why.
- `doctor` reads the account's report once: readable with its newest day, or the reason (404: who can read it).
- A day read less than 12 h after it ended is provisional (GitHub updates Actions storage within 6 to 12 hours):
  `daily` records it — and a day whose report could not be read — in `index.json` (`github_provisional`), and every
  later run reads each such day of the last 7 again once the report can be read; a day already written keeps its
  files whenever its report cannot be read (a re-read or a hand-run `daily --date`). `monitor` lists the
  GitHub amounts its window leaves out in the new `outside` field of its history line.
- Scheduled jobs (launchd, cron) carry the PATH of the shell that installs them: launchd's own finds no Homebrew
  `gh`. With `providers.github.bill` set, `doctor` flags a daily job installed before 2.6 — run
  `ai-cost install --schedule-reports` again.
- Header warnings: Copilot reviews counted but not priced (no usage report), a configured GitHub plan booked beside
  the seats the report bills, and a `github.copilot` block left in the user's prices file.

## [2.5.0] - 2026-09-26

### Changed

- `ai-cost install --schedule …` / `--schedule-reports` refuse (exit 2) when this copy runs from npx's cache, which
  npm may prune: a job registered there would stop in silence. The rest of the same call (`--init-config`,
  `--unschedule…`) still runs; install globally (`npm install -g ai-costs`) and schedule from there.

### Added

- The npm package **`ai-costs`**: `npm install -g ai-costs` (or `npx ai-costs`) gives the same `ai-cost` command. It
  carries the same single-file program as the Python distribution and starts it with a Python 3.9+ found on the
  machine (`python3`, or `AI_COST_PYTHON`); installing it runs nothing and downloads nothing.
- Every Codex row carries its `client`: the program that wrote the rollout (`originator` — `codex_exec`, or
  `codex_work_desktop` for the Codex app, whose sessions may name no ChatGPT plan). It is in `--format json --detail`.
- Config `outside_scope_clients`: clients whose sessions are outside the work you track. A billing rule never
  applies to their rows (a plan their file names still does), so rows without evidence stay unknown and out of the
  real group; the API-only group still prices their tokens. The report header and `doctor` say them apart
  (`… from clients outside scope, left unknown on purpose`) and never ask to fix them — a provider with unknown
  rows in scope as well gets its `!!` for those alone. `doctor` lists each listed client with the rows it matched
  (a typo shows 0); an empty name is a config error. `reconcile` notes them apart from the rows a rule could place
  (the JSON history line gains `outside_scope`).

## [2.4.0] - 2026-09-25

### Added

- `ai-cost install --init-config` prints what to put in the new file — your plans, and the billing rule of every
  provider whose session files cannot say how you paid — with the link to the setup guide; on an existing file it
  points to `ai-cost doctor`.
- `ai-cost doctor` shows the setup: each declared plan, a CLI whose files never say how a session was paid and has no
  `providers.<name>.billing`, a provider used on a plan that no subscription covers, and one line per provider with
  its rows of the last 24 h by billing (on a plan, per token, unknown) and the rule applied. Every `!!` line names the
  key to set and the value that fits. The usage logs (the default one and those in `usage_logs`) are listed as
  sources, and the budgets `monitor` checks are shown.
- `ai-cost --help` ends with where to start and the link to the setup guide; every `install` option has a description.
- The JSON report's `real` group has `unknown_by_provider` (the rows of unknown billing a rule could place, per
  provider) and `unfigured_ledger` (ledger rows without a figure); the two sum to `unknown_billing`.

### Changed

- `doctor` no longer counts a CLI you do not use as a problem (a `--` line naming the variable that points at its
  home); a session directory that cannot be read, and finding no usage anywhere, are. A state directory that does
  not exist yet but can be created is `ok`; a file or a dangling link in its way is a problem.
- A plan declared without `covers` pays for the provider the price registry names for it: neither the report
  header nor `doctor` says any more that no subscription covers that provider. A plan with `covers` pays for what
  they name.

### Fixed

- A CLI's session directory that exists but cannot be listed (an unreadable `~/.codex`, `~/.claude`, …) crashed
  `report` and `doctor` with a `PermissionError` on Python 3.9–3.12 and was read as empty in silence on 3.13+; it is
  now a counted skip (`cannot list: …`) in the report and a `!!` line in `doctor`, on every Python; one project
  directory that cannot be listed is skipped on its own and the other projects are read.
- The report header no longer says GitHub plan rows cost nothing when `copilot_plan_exhausted` or
  `actions_plan_exhausted` already prices them.
- The report header's line about rows of unknown billing names each provider, its count and the values its rule can
  take.
- The shipped budgets are 0 (no check): `monitor` reports a breach only against budgets you set. A config file
  written by an earlier `install --init-config` keeps the budgets it copied then (150 / 2500 USD); edit or remove
  them there.
- `ai-cost install` without an action, or `--force` without `--init-config`, is a usage error (exit 2) that says what
  to give.
- The README's links point to the GitHub repository, so they work on PyPI too; help texts and the daily report's note
  on split subscription shares no longer cite internal decision records.

## [2.3.0] - 2026-09-24

### Added

- Provider `alibaba` (Alibaba Cloud Model Studio, international/Singapore list prices): `qwen3.8-max` (2 / 6 USD per
  1M, cache hits at 10 % of the input price), `qwen3.8-flash` (0.15 / 0.47), `qwen3.7-plus` and `qwen3.6-flash` with
  their 256K–1M long tier. A usage-log row with `provider: alibaba` and one of these model ids is priced like any
  other; `ai-cost prices check` verifies the amounts against the Model Studio pricing page.

## [2.2.3] - 2026-09-23

First public release on PyPI and GitHub.

### Changed

- The README opens with the Quantum Media Technologies wordmark and closes with a "Made by" line, both linking to
  www.qmediat.io/open-source; the copyright line names the company as LICENSE does.
- The distribution name on PyPI is **`ai-costs`** (`pip install ai-costs`): PyPI refuses `ai-cost` as too similar to
  an existing, empty project. The command stays `ai-cost` and the package stays `ai_cost`.

## [2.2.2] - 2026-09-23

Tagged, never published.

### Changed

- The price drift check identifies itself as `ai-cost/<version> (+https://github.com/qmediat/ai-cost)` and no
  longer retries as a browser when a vendor page refuses it: such a page is reported as `fetch-failed` and its
  prices are maintained by hand in your prices file.

### Added

- `SECURITY.md`: where to report privately, and a plain statement of what the tool reads and when it touches the
  network.

## [2.2.1] - 2026-09-23

Tagged, never published (2.2.0 was tagged but never published: its usage-log path check skipped an
absent file below a symlinked directory such as macOS's `/var`).

### Fixed

- A usage-log path below a symbolic link to an existing directory (macOS `/var`, `/tmp`, a linked home) is treated
  like any other path: only a link whose target is absent makes the path a counted skip.

## [2.2.0] - 2026-09-23

Tagged, never published.

### Added

- **Per-project scope.** Every row carries the working directory its CLI ran in (a Codex CLI rollout's `cwd`, a
  Gemini CLI folder mapped through `~/.gemini/projects.json`, a Grok Build CLI session directory), so `--project DIR`
  and a plain `report` run from inside a project keep that project's rows on every source; the report header counts
  what was kept, left out and unscoped.
- **Grok Build CLI source** (`grok-build`): one row per turn and model from `~/.grok/sessions/<cwd>/<id>/usage.json`,
  priced from the CLI's own cost estimate.
- **`ai-cost daily`**: one UTC day's reports — `global.{md,json}` over every project and one `<project>.{md,json}`
  per project touched that day, plus `index.json`; `install --schedule-reports [--at HH:MM]` runs it every morning
  (launchd on macOS, cron elsewhere).
- **`ai-cost reconcile`**: the local count of one provider against the figure its console shows, with a tolerance and
  a history file; exit 1 above tolerance.
- `doctor` shows both schedules, the newest daily index and the last reconciliation.
- `grok-4.7` in the price registry.

### Changed

- The `Calls` column is `Runs`; `Model calls` shows the requests a source reports.
- `reconcile` counts API-billed rows only and carries the report's warnings; `daily` splits a day's plan shares
  between projects by their API-equivalent share instead of repeating them, fails loud on a project it could not
  write, and names a day whose rows were all unpriced.

### Fixed

- A usage-log path that is a symlink loop or a dangling link is skipped and counted on Python 3.13 and newer, where
  `Path.resolve()` no longer raises on a loop.
- A zipapp reached through a symlinked directory (`/tmp` on macOS, a linked `~/bin`) recognises its own plugin
  bundle marker: the location check resolves symlinks on both sides.

## [2.1.0] - 2026-09-21

### Added

- **Plugin boundary** (`ai_cost.plugins`): a `Source` (`collect(ctx)`), an `Enricher` (`enrich(rows, ctx)`),
  doctor lines and a tests package per plugin; discovered through `importlib.metadata` entry points
  (group `ai_cost.plugins`), `plugins: [...]` in the config, `AI_COST_PLUGINS`, or the `ai_cost_bundle` marker of a
  bundled build. Plugin settings live under `plugin_settings.<name>`; `--setting NAME.KEY=VALUE` overrides one run.
- Gemini CLI source (`~/.gemini/tmp/*/chats/session-*.jsonl`).
- `scripts/build.py` builds the single-file zipapp of the package; the published artefacts are checked before every
  release.

### Changed

- Providers are a registry: the set is what the price book names (built-in plus the user's file); an unknown
  provider without a price follows `--unpriced`.
- Row kinds are neutral (`transcript`, `session`, `chat`, `log`, `ledger`, `review`, `copilot`, `actions`) and every
  row names its `source`; a per-session cost is split across the session's rows by `share`.
- A row's billing comes from what its source saw (a Codex CLI rollout naming a plan is a subscription turn; a
  usage-log line says `billing`), then from `providers.<name>.billing`, and stays unknown without evidence. The
  public default for Claude Code transcripts is `mixed`: a fresh install counts them as unknown billing until the
  config says how the account pays.
- The shipped `config.json` has no subscriptions, no default model and a generic vendor profile.

## [2.0.0] - 2026-09-20

### Changed

- The single-file tool became a typed package (`src/ai_cost/`, one module per concern) shipped as one executable
  zipapp; tests are named functions run by pytest and by the shipped file's `selftest`.
- Every boundary is a dataclass or an enum; price shapes and provider rules are dispatch tables; every skipped record
  is counted and shown by `doctor`.

### Added

- `report --attribute` — cost attributed to named scopes (branches, workspaces, pull requests, path patterns).
- `ai-cost log --from-response` for raw Anthropic, Google and OpenAI responses, with the provider-native counter
  names, so every pricer keeps its semantics.
