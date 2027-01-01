# Current Phase

**Phase 8 — Party Simulation (AIG step 16): merged** as
[#68](https://github.com/clydepro/encore/pull/68) for issue
[#67](https://github.com/clydepro/encore/issues/67). The party the profiles always described now
runs: `tests/party_simulation/test_party_simulation.py` replaced its bootstrap skip with a driver,
the fixture publishes a 15,000-song `library.db` through the real Builder, and the baseline party
— SAPRS 14.11's 40 guests for an hour — closes four ledgers exactly in about 42 minutes of wall
clock on the development machine, nightly, in the `long-running` job that milestone 15 grew for
this.

**Between step 15 and this one, the dependency chore ran again:**
[#66](https://github.com/clydepro/encore/pull/66) answered the `uv-audit` failure the lockfile
could answer (#65: `filelock` and `opentelemetry-api` bumped to the minimum advisory-fix versions,
`ignore-until-fixed` for the Pillow advisory whose subject is `ImageMath`, which Encore does not
call — the whole argument is in `pyproject.toml`'s comment), and Dependabot's actions group
[#64](https://github.com/clydepro/encore/pull/64) merged on top of it. The one alert the lockfile
cannot answer stayed open, as designed: a fix for it is a version that does not exist yet.

Phases 1–7 are merged:
[PR #20](https://github.com/clydepro/encore/pull/20) (domain, bus, configuration),
[PR #22](https://github.com/clydepro/encore/pull/22) (repositories, Builder — closed #19),
[PR #24](https://github.com/clydepro/encore/pull/24) (search, playback, queue — closed #23),
[PR #26](https://github.com/clydepro/encore/pull/26) (HTTP, HTMX, SSE — closed #25),
[PR #27](https://github.com/clydepro/encore/pull/27) (administration — closed #28),
[PR #33](https://github.com/clydepro/encore/pull/33) and its eleven hardware findings, #38
through #59, and
[PR #40](https://github.com/clydepro/encore/pull/40) (the first dependency chore).

## Delivered

- `tests/support/party_scenario.py` — the planner. Profile plus corpus in, one frozen `PartyPlan`
  out: every guest action, operator action and chaos event with its minute attached, from one
  seeded `random.Random`. `ExpectedCounts` must equal the profile's arithmetic *exactly* —
  `2 searches per guest-minute` is 96 searches and a plan that quietly under-plans is an
  `AssertionError` at plan time, before anything runs. This is the installer's pure-planner
  architecture (`apps/installer/plan.py`) turned at a party, and it is what `ai/HANDOFF.md` asked
  for by name: a scenario in, a ledger out.
- `tests/support/party_sim.py` — the executor, and the `PartyReport` that is the milestone's whole
  product. Guests are `httpx` clients on the real ASGI app, each holding a hand-driven `Stream`
  on `/events`; the operator is an admin session acting through `/admin/...`; playback advances by
  submitting ticks through `call_async`, exactly the way a request crosses the seam, so ADR-012's
  one appliance thread is never violated by the conductor; engine deaths are real `MockMpv.crash()`
  calls on the appliance thread, and the supervisor's backoff runs on the party clock, honestly.
- `tests/party_simulation/conftest.py` — the corpus. Synthetic files through `tests/support/media.py`
  (the same generator every other suite uses), published by `apps/builder/pipeline.run` — the real
  Builder, SAPRS 14.2's "the fixture is the pipeline" at 15,000 files — and summarised through
  `LibraryStore` so a plan and a running appliance cannot disagree about a song that exists.
- `tests/unit/test_party_scenario.py` — the fast half, ten tests in milliseconds: determinism,
  the arithmetic, corpus membership, chaos placement, the sentinel rule, and one test whose job
  is to fail if any profile field ever stops being read.
- `tests/party_simulation/test_party_simulation.py` — six scenarios at the size the milestone
  names: the full hour, the ceiling that refuses in ones, two engine deaths that cost exactly two
  songs, reconnects that arrive at snapshots, a search-only party whose every answer must contain
  what was asked, and the honesty test that lists what was compressed (only the clock) and what
  was not (the corpus, the concurrency, the HTTP).

## The finding that mattered: the rows know better than the prose

The first draft of the conservation ledger asserted `accepted == rows + removals + clears`,
against what the service *docs* say an admin does. It disagreed with the database by exactly the
number of removals, and the database was right: `QueueService.remove` **marks** a waiting row
`REMOVED` and compacts the positions; `clear` is the only admin action that **deletes**. The row
for a removed song stays in the table on purpose — it is the audit trail SAPRS 8.8's page shows.
`_assert_ledger_closes` now states both sums — conservation (`accepted == rows + clears`) and
composition (`rows == ended + marked + active`) — so the distinction is guarded by arithmetic
rather than remembered in prose. The general shape of the lesson is #41's again, one layer up:
*an assertion written from a diagram tests the diagram*; an assertion written against the rows,
after the rows disagreed, tests the product.

## Three decisions worth carrying

- **A sentinel guest, not a margin.** Guest 0 is never given a stream fault, on purpose, by the
  planner. That is what lets the headline SSE assertion be `sentinel.frames["SongQueued"] ==
  accepted` — exact — while every other guest's streams are asserted behaviourally (a snapshot
  arrives on reconnect, a paused stream resumes). Forty approximate witnesses cannot prove a
  fan-out exact; one perfect one can, and the other thirty-nine prove it was not rigged.
- **Profiles are test data, and every field has a consumer.** `library.artists`,
  `library_albums` and `activity.sse_clients` had been declared in all five profile files and read
  by nothing since milestone 2 — #52's bug class parked in the suite's own data. The planner now
  consumes each (the corpus fixture builds the library the profile describes), and a unit test
  fails if a field goes decorative again.
- **The conductor is HTTP-shaped.** Playback advancement in a compressed minute is a queue of
  `call_async(tick_once)` submissions, not a test-thread poke at the player. It costs a little
  wall clock and it buys the ordering assertions their meaning: if a refactor ever moves one
  handler off the appliance thread, the party's FIFO walk is the test that says so first.

## What the next phase inherits

1. **Documentation (AIG step 17)** — the last numbered step, and by now most of it exists: the
   SAPRS, the AIG, the AEP, `docs/Developer/`, the ADRs, generated OpenAPI. What is owed: a
   read-through against the shipped appliance for the things only step 16 noticed (the queue
   table keeps removed rows; `--party-profile` is a thing an operator's successor can run), a
   privacy/architecture statement complete enough to stop needing ADR addenda, and whatever
   `docs/Administrator-Guide.md` missed while the installer was being fixed six times.
2. **The Raspberry Pi bring-up checklist**, unchanged from step 15: no test proves sound reaches a
   speaker, and the party has now given that machine a reason — a Pi 4 that serves 40 streaming
   guests *and* plays gapless audio is the actual product, and the stress profile is the file to
   run there (`--party-profile tests/party_simulation/profiles/stress.toml`, on hardware, once).
3. **The long-running job's budget.** The baseline party is 42 minutes of wall on a fast machine;
   the `long-running` job has 120 and currently spends roughly 70. On a Pi (nobody's CI runner)
   the same run will need the `@pytest.mark.timeout(3600)` re-examined, and the nightly job stays
   the only place any of this runs — the suite's honesty depends on that schedule being real.
4. **Coverage floor** — carried from step 15: raise `fail_under` deliberately, decide whether
   `apps/` belongs in coverage's `source`, and say so in `docs/Developer/Testing.md`.
5. **`GET /admin/sessions`?** — carried from phase 5, unchanged.
6. **MusicBrainz debts** — carried from step 15: the Cover Art Archive credit line the UI does not
   render, stale release ids surviving until `--full`, and whether an upgrade's first build should
   say more about contacting the network.
7. **The unfixed Pillow alert** — [#65](https://github.com/clydepro/encore/issues/65) stays open
   for the advisory whose fix does not exist yet; the ignore in `pyproject.toml` is dated by the
   issue, and closing #65 means deleting that ignore, not just the issue.
