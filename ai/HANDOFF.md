# Handoff — after AIG step 16 (Party Simulation)

For whoever picks this up next. Read with
[`current-phase.md`](current-phase.md) (what was done) and
[`context/milestones.md`](context/milestones.md) (what exists). Precedence is unchanged: task
request → SAPRS → AIG → ADRs → AEP (AEP 2). This page is a pointer, not an authority, and it will
be wrong faster than the SAPRS is.

State as of this writing: **Phases 1–6 are merged (#20, #22, #24, #26, #27, #33). Step 15 then
broke five times on the commands in its own documentation — #38, #41, #43, #44, #46, all fixed —
a sixth time on the hardware it was installed on (#48, below), and a seventh time on the artifact
that hardware asks the Builder to produce (#51, merged as #54), whose verification turned up two
more (#52, #55) — both fixed on this branch, together with
[#57](https://github.com/clydepro/encore/issues/57), which those two found: the grey tiles had a
third cause, and the feature that was supposed to have prevented them had never been switched on.
The dependency alert chore merged twice more: #40/#39, then
[#66](https://github.com/clydepro/encore/pull/66)/#65 — the `uv-audit` gate, answered for
everything the lockfile can answer and filed for the one it cannot.**
**Phase 7 was that chore, and
[PR #68](https://github.com/clydepro/encore/pull/68) closed AIG step 16 for
[#67](https://github.com/clydepro/encore/issues/67): the Party Simulation driver runs the
profiles end to end — 40 concurrent HTTP guests with live SSE streams over a Builder-published
15,000-song library — and the ledgers close exactly.** The planned work is step 17
(documentation); the unplanned work is what hardware keeps turning up. The
appliance now installs itself:
`sudo ENCORE_ADMIN_PASSWORD='…' ./scripts/encore-install install`, from a clone, on a machine that
had nothing on it a minute before. A guest scans a code printed by the appliance itself, an
operator's password can be set before the box boots, and `encore-install verify` answers SAPRS
13.11's acceptance list with a fix under every line that is not green.

**#48 is the one to read if you have ever watched this thing refuse to play.** An installed Pi 4
accepted every request and made no sound for an hour, in both mp3 and m4a, while `/health` said
`playback: healthy, mpv running as pid 503668`: `audio.device: default` is ALSA's "first card", the
first card is HDMI, and mpv's reply to a device it cannot open is the same `file_error` it gives for
a file it cannot demux. The appliance is now able to tell those two apart (`encore/playback/fault.py`),
logs the machine rather than blaming the last guest, and reports `degraded` until something plays.
The lesson generalises past audio: **a component being alive is not the job being done.** Every
health source in this repository was re-read with that question — "what would this component have to
be unable to do while still answering `healthy`?" — and the answers are in
`apps/server/appliance.py:444-495`: `library` checks the database is readable and non-empty, `runtime`
checks the schema is current and the file is writable, `search` checks the FTS5 table opens. Each of
those is a thing the component cannot do its job without, which is the symmetry #48's fix was
measured against.

One is not covered, and it is the same shape: **a library whose files have all moved reports
`healthy`.** Every path on every song then fails, every failure is correctly a *song* fault (so the
queue keeps moving, which is right for the corrupt file in track 7), and the appliance plays nothing
while four components say they are fine. That is #48 one layer up, created by this fix's deliberate
choice that file refusals cost the appliance nothing, and it wants a rate rather than a kind — see
[#49](https://github.com/clydepro/encore/issues/49).

**#51 is the one to read before you touch a cache key, a digest or an identity.** The appliance
played and showed a grey tile for every cover, because `encore-builder` could not finish: the artwork
stage deduplicated on the digest of the bytes it *found* and named the cache file after the digest of
the bytes it *wrote*, and normalization makes those different — 224 embedded payloads in this box's
library produce 222 images, so two `artwork` rows tried to name one path and the `UNIQUE` index
stopped the build inside its own transaction. What makes it a lesson rather than a typo is that both
the module docstring and `ArtworkOutcome.assets` already stated the rule correctly; the loop had a
different key, and nothing between stage 5 and the database checked the promise. The general form:
**a digest is a claim about one particular byte string, and at every place a cache, key or identity
is derived, that has to be the byte string the consumer will compare.** The `sha256` column and the
`relative_path` are what the Server, the incremental cache and a copy of `library.db` between two
machines all compare; the file's tag block is not, and was never going to be.

Verifying that on hardware turned up two more, and both are the same sentence about a different
layer. [#52](https://github.com/clydepro/encore/issues/52): an *incremental* rebuild — the
default, and what a timer runs — publishes a library with zero artwork references, because
`Reusable.artwork` is loaded from the previous library, documented in its own words ("so an
unchanged build writes zero images"), and read by nothing. A cache field with a loader and no
consumer is the bug class, not the field. And
[#55](https://github.com/clydepro/encore/issues/55): `encore-install upgrade` decides the application
is already current by comparing `pyproject.toml` byte for byte, so a release that changes only Python
is invisible to the planner — sixteen files behind on this box, and a plan of four steps with no copy
in it. #46 was a check that asked about the file when the answer belonged to the user; this is a check
that asked about the manifest when the answer belonged to the tree.

**#57 is what happened after #52 was fixed**, and it is the first finding in this list that was not a
broken mechanism. The tiles were still grey, the artist column still had an "01" in it, and the
reason was that three things which had all been built were each waiting for someone to ask:
enrichment, which had no configuration key and therefore ran only in the terminal where somebody
typed `--musicbrainz` — which is to say never, on a machine whose builds are run by a timer;
`_gaps`, which asked whether a field was *empty* and so believed `artist: 01` and `date: 24` the way
an `is_placeholder` check believes `Various Artists`; and SAPRS 6.7, whose one artwork rule is right
about M4A and silent about FLAC, so 463 albums were grey in a library where nothing in the build had
ever been able to make a picture. ADR-016 is the decision that names the second source — exact
matches only, both folded names, because a wrong cover is a lie about where something is and a grey
tile is only a gap.

Two of #57's parts are that same cache-with-no-reader bug class again, and one of them is in the
file that fixed #52: `albums.musicbrainz_release_id` was in the schema and in no INSERT, and
`PreviousEnrichment.release_id` was in a dataclass, documented, and in no loader, so an album
identified in March was searched for again in October. The third is worse than a bug, because it was
shaped like a feature: the reuse path sat inside `if options.enrich`, so `--offline` — the option an
operator chooses *because* they care about the library — rewrote every previously enriched value back
to the tags. Asking nothing is now free and forgetting is not.

**#67 is the one to read before you assert about a database you did not ask.** The party
simulation's first conservation ledger asserted `accepted == rows + removals + clears`, written
from the admin routes' docstrings, and it disagreed with `runtime.db` by exactly the removals.
The database was right: `QueueService.remove` *marks* a waiting row `REMOVED` and compacts the
positions; `clear` is the only admin action that *deletes*; the removed row stays, because it is
SAPRS 8.8's audit trail. The general form is #41's sentence one layer up — **an assertion written
from a diagram tests the diagram**; the ledger that matters is the one written after the rows
disagreed, which states both sums (conservation and composition) so the distinction is guarded by
arithmetic rather than remembered in prose. #52's class showed up a second time in this phase's
own data, smaller: three profile fields had been declared in every TOML since milestone 2 and
read by nothing, and the fix is not just the consumers but
`tests/unit/test_party_scenario.py`, which fails when a declared field goes decorative again.

1700 tests pass in the standard gate, 93.7% coverage (95.1% of `encore/` lines), `ruff` and
strict `mypy` clean across `encore/`, `apps/`, `tests/` and `tools/`. Three new ADRs (014, 015,
016), and a regression file for every numbered product failure; #67's finding changed no product
code — the party's own ledger assertions are where that lesson lives now.

**Nothing here has met a Raspberry Pi.** The sentence was written in the last handoff about the
guest interface and about the administrative interface; now it is about the install itself, and it
is a sharper problem, because everything in phase 6 is *about* a machine and every test in it runs
on someone's laptop. The installer's host is a seam and its filesystem is real, so what is proven
is that the plan and the bytes are right — not that `audio` group membership means what Debian
thinks it means, or that `systemd-tmpfiles` behaves the way `tmpfiles_text` assumes, or that a Pi 4
with 1 GB of RAM resolves this dependency graph inside a timeout. **Run the manual steps on
hardware once before calling step 15 closed**, and file what surprised you; that checklist is
`docs/Administrator-Guide.md`'s installation section, which the installer automates and which is
authoritative in a way no test can be.

It has now: the box this is written on is a Pi 4, and it produced #48 — which is that checklist
earning its keep, and the first of the six findings that no staged filesystem could have raised.
Two of the sentences above are still true of the tests and no longer true of the product: the
appliance has met `aplay`, a real `audio` group, an HDMI port with nothing on it, and a systemd unit
that ran for hours. What has *not* met hardware is the 1 GB RAM case and the removal scopes.

## Start here

1. **`tests/support/party_scenario.py`** — the party as pure data: profile plus corpus in, one
   frozen `PartyPlan` out, whose `ExpectedCounts` must equal the profile's arithmetic exactly. The
   installer's `plan.py` is the precedent, and the shape is the point: a scenario nobody can
   review without running it is a scenario that reviews itself, and #52's class (a declared field
   with no reader) is what the planner's checks exist to keep out.
2. **`tests/support/party_sim.py`** — the executor, and every decision about what the party is
   allowed to compress: the conductor crosses into the appliance only the way a request does
   (ADR-012, module docstring), guest 0 is the SSE sentinel on purpose, and the operator acts
   while the queue is still because a ledger needs a moment to count against.
3. **`tests/party_simulation/test_party_simulation.py`** — the six scenarios, and `_assert_ledger_closes`,
   which is the #67 finding kept as arithmetic: removals mark rows, clears delete them, and both
   sums are asserted against the table rather than the prose.
4. **`docs/adr/ADR-012-*.md` and `ADR-011-*.md`** — the two rules a party is most likely to
   violate quietly. If the FIFO walk in the driver ever fails, read them before reading the diff.
5. **`apps/installer/`** — unchanged from step 15, and still the model for the above: `layout.py`
   (the one place an absolute path appears), `plan.py` (pure), `execute.py` (the only writer),
   `system.py` (the seams and the questions the machine is allowed to be asked). When a step
   there starts calling `os.geteuid()` or `Path.exists()` directly, the test double has already
   started lying.
6. **The documentation itself** — step 17's subject is everything above this list: the SAPRS, the
   AIG's delivered promises, `docs/Administrator-Guide.md`'s manual steps (which are the
   specification the installer is measured against, and where the two disagree one of them has a
   bug and it is not necessarily the installer's), and the claims in `docs/` that the party just
   proved or disproved.

Then `tests/party_simulation/README.md`, which is this phase told as instructions, and the two
bounded files (`test_queue_and_playback.py`, `test_admin_in_the_room.py`), which are why the
driver's assertions read the way they do.

## Things that will surprise you

- **The plan is pure and the state is an argument.** `plan.py` never touches the filesystem, and
  the first draft did — four `Path.exists()` calls in the removal planner. They are now
  `ApplianceState.present`, populated by `system.observe()`. The reason is not aesthetics: a plan
  you can compute in a unit test is a plan you can review, and `--dry-run` is a lie if the planner
  can see a file the executor cannot.
- **`--root` renders staged paths into the files it writes**, so a staged tree is bootable rather
  than merely present. That is how the e2e test works and it is also a safety property: a staged
  unit file pointing at `/var/lib/encore` would be a test suite that writes to a production
  database. `Layout.staged()` is idempotent for the same reason — a path already under the root is
  returned unchanged — or the second install nests the prefix inside itself.
- **A preserved configuration is reported by name, not respected silently.** An existing
  `config.yaml` wins over every flag (13.8) and the run says `server.port is 9100 there, 8099
  asked for`. The comparison is of *parsed values*, so a comment somebody added is not drift. The
  distinction took two attempts to get right: bytes-made-equal hid real edits, and comparing the
  file against the in-memory model made every staged install report a hundred path differences.
- **`install --dry-run` is the plan command.** There was a sixth command, and it was removed: a
  separate `plan` duplicates what install does and drifts from it, which is the failure mode this
  whole phase is about.
- **`--dry-run` does not need `--yes`.** 13.10's guard is about performing a deletion, and a rule
  that blocked the rehearsal would only teach people to run the real thing to see what it says.
- **`ENCORE_ADMIN_PASSWORD` is read by the Server, not by the installer.** The installer writes it
  into `/etc/encore/environment` (mode `0600`) and that is the whole of its part; the appliance
  seeds its own credential on first boot, on the appliance thread, because it is a write to
  `runtime.db` and ADR-012's rule is what makes the rest of startup safe to reason about. A root
  process inserting rows into a database the service owns is how an install ends with a `runtime.db`
  whose journal is owned by root. `reset-credential` is the deliberate exception, and ADR-014 lists
  it as debt.
- **The QR code's URL is owned by one property.** `ServerConfig.guest_url` is read by `/qr`,
  `/api/v1/info`, the page footer and the installer's report. There is no `?url=` parameter, and
  there never will be — a QR endpoint that encoded a caller's string is an appliance that will
  print a phishing code about itself, and the page is public on purpose.
- **The QR page is public and cached, and both are arguments rather than oversights.** The address
  is already on every guest page's footer; behind the session cookie it would be a code only the
  operator can print. And SAPRS 10.10's two cache rules ("never cache mutable state", "cache
  artwork") both misfit it: a code is immutable until a restart, which is the lifetime of an asset.
- **The wheel is a deliverable and the test suite cannot see it.** `test_packaging.py` builds the
  artifact and opens it. Everything in `pyproject.toml`'s `packages` list is checked against the
  tree rather than against a list, so adding a package forces the same decision here. Note the
  namespace exception: `apps` has no `__init__.py` on purpose and the test says why.
- **A double that never says no is not a check.** #38 and #41 were both found by running the
  installer's own documented command in a root shell, and both had been invisible to a green suite.
  #41's is the sharpest: `RecordingRunner` answered every unrecognised command with success,
  including `chown root:encore` on a machine the test had just declared had no `encore` group — so
  the rehearsal rehearsed an ownership change that never happens, and 19 tests changed behaviour
  when the fake was given that one way to refuse. The general form, for whatever suite you write
  next: a fake's defaults are assertions too, and the ones nobody chose are the ones that lie. And
  the corollary, learned a commit later: #41's own root-only test — the one file that skips unless
  `geteuid() == 0`, so the one test CI has never executed — was red when it finally ran. A guard
  that only opens on hardware has to be walked through on hardware, once, before it counts.
- **…and a check can ask the right question about the wrong thing.** #46 is not a fake that could
  not express a state; every answer in the report was *true*. `_environment` asked whether
  `/opt/encore/venv/bin/encore-server` had an execute bit, it did, and the appliance could not
  start — because a script is a pointer to an interpreter, the interpreter was a symlink into
  `/root` (uv downloads Python 3.12 there when root runs the install on a Debian 12 box), and
  `/root` is `drwx------`. The `encore` account never gets there, so `mode & 0o111` was a correct
  answer about an inode for a question about an identity. When you write the next check that ends in
  a permission bit, ask which *user* the claim belongs to first; and when a fix detects a broken
  machine, make sure the same command can also repair it — #46's first cut made the finding a
  prerequisite failure, and `install` duly refused to fix the thing it fixes.
- **…and a double that cannot describe a machine cannot test on it.** #43 was not a fake answering
  yes; it was a fake with no way to say "systemd is running *and* there is no unit yet", which is
  every machine before its first install. `systemd=True` implied an empty `ServiceState.detail`,
  `checks.py` inferred the service manager from that string, and so every state the suite could
  build agreed with the inference. The bug's shape is the lesson for step 16: **the missing test
  case was not a missing assertion, it was a missing field.** A guest model, a player model or a
  network model that can only be built in the combinations the code already handles will hide
  exactly this, however many of them you write.
- **…and the same is true of a service.** #59 is #43 one layer out. Every `MusicBrainzClient` fake
  in the suite could answer, miss, or be down — and musicbrainz.org's fourth state, `HTTP 503`,
  *"currently busy, please try again later"*, was being fed into the `down` arm, which is the one
  arm with a consequence. 75% of the requests in a measured sample were that state, the same build
  asked three questions out of several hundred, and the report said the network had failed it. When
  you model an external service for step 16, count the answers it can actually give rather than the
  ones your code branches on: "no", "not found" and "not now" are three, and a double that folds
  the third into the first hides a whole class of bug in the fold. The check that caught nothing here
  was `available`'s own docstring, which had said "five in a row" since #22 while the counter behind
  it subtracted nothing. A promise in prose that no test re-states is a promise the code is free to
  break, and this one was broken by the file that made it.
- **A per-run limit is only per-run if one object holds it.** #59's fix added a cooldown, and the
  first build of it took 43 minutes rather than 33; chasing that led to `run` calling its own
  `_client()` helper once *per stage*, so a build had two clients and every number that docstring
  called per-run was really per-stage: twice the request cap, twice the patience, six cooldowns
  where the policy said three, and a one-request-per-second clock that restarted at the boundary
  between them — which is the published rule, and two clients taking turns is two requests in a
  second. The general form: when a new limit is expressed as instance state, grep for the
  constructor. Counting constructions is also the only test that catches it — an injected client is
  shared by construction, so a suite that injects one cannot tell the difference, which is why
  `test_a_build_carries_its_whole_conversation_in_one_client` patches the class instead.
- **Patience needs a budget, or it looks like a hang.** A retry that waits is correct right up to
  the build that spends an hour waiting on a ten-minute job. `PATIENCE` is 10 minutes per run,
  spent, after which rows still count and only the sleeping stops: the run still ends honestly with
  `left to ask`, and the duration stays describable. Any policy whose worst case is "wait", and
  especially any policy that waits on somebody else's capacity, wants its worst case written as a
  number somewhere a test can read.
- **`segno`, not a hand-rolled encoder.** A QR symbol is data encoding, Reed-Solomon over GF(256),
  mask selection by penalty score and a format string, in that order, and a mistake in any of the
  four produces an image that looks correct and does not scan — which surfaces at a party. The
  dependency is pure Python, BSD, vendored nothing. The unit test asserts byte-equivalence with
  what `segno` itself writes plus the standard module-count formula, because this segno version
  ships no decoder and a raster round trip would drag Pillow into a test of a URL.

## If you pick up step 17 (Documentation) — or the party after it

- The installer's seams remain the model for "test the thing that touches a machine": a pure
  planner, an executor behind an interface, a host that is an argument. Step 16 proved the model
  transfers: `tests/support/party_scenario.py` is `apps/installer/plan.py` aimed at a party, and
  `party_sim.py` is `execute.py` whose machine is an appliance. A step 18 of this shape would
  copy the pattern a third time, not invent one.
- The party suite is the slowest thing in the repository and the only one that runs nightly; that
  schedule is load-bearing. A green PR that never ran the party is a PR that tested everything
  except the milestone's claim, so if `long-running` starts failing or drifting, fix the job
  before anything else — `ai/current-phase.md` item 3 is the budget question it will raise first.
- The stress profile (120 guests, four minutes of weather each) has never been run anywhere; the
  baseline hour has never met a Pi. Those two runs are the hardware checklist step 15 owed, and
  step 16 gave it a reason: the product is the machine that does both at once. The stress profile
  is also the file to re-check before promising anything about `queue.max_items` to a real venue —
  refusals are cheap to simulate and expensive to get wrong.
- Coverage: `apps/installer` is not in coverage's `source`, and neither is `apps/server`. If that
  is wanted, decide it in `docs/Developer/Testing.md` rather than by editing `fail_under` silently.
