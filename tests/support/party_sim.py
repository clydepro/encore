"""Executing a planned party against the real appliance, over HTTP and SSE (SAPRS 14.11).

The other half of milestone 16's shape — `party_scenario.py` decides what happens, this
module lets it happen, and the `PartyReport` that comes out is the ledger. Everything
below the requests is the shipped composition root: `composed_appliance` →
`apps/server/appliance.py:build`, real routes, real templates, real event bus, real
databases, the `MockMpv` double the whole suite shares (SAPRS 14.4). What is *not*
faked is the part `ai/HANDOFF.md` warns about: guests get real 409s when the queue is
full, real dropped connections when the profile says phones walk outside, and a real
dead process when the profile says mpv died. A party simulator whose guests never fail
is #41's trap with a bigger number in front of it.

Three decisions are load-bearing, and each is worth the paragraph it gets:

* **The conductor crosses the boundary the way HTTP does.** ADR-012's one appliance
  thread is preserved exactly: every mutating call is either a request or a
  `call_async`, never a service method reached from the test thread. The conductor
  advances playback by submitting `tick_once` the way `run_ticks` does — which is what
  makes the party's minutes compressible without making them fictional. Time still
  passes one tick at a time, in the order the queue's rules expect, and the clock the
  services read is this file's, which the ticks advance; the supervisor's restart
  backoff is clock arithmetic (`supervisor.py`), so a death at 20:00:00 recovers on the
  next tick, honestly.
* **Guest 0 is the sentinel.** The planner keeps every stream fault off index 0 on
  purpose: SSE conservation is asserted exactly — one `SongQueued` frame per accepted
  request — and an exact count needs one connection that never blinked. The other
  guests reconnect and fall behind, and their frames are asserted as behaviour (a
  snapshot arrives, a stream resumes) rather than arithmetic, which is the honest half
  of that claim.
* **The operator acts while the queue is still.** Each minute runs guest actions, then
  chaos, then operator actions, then playback. Not realism (an operator does act
  during a song) but accountability: a removal is counted against a queue that cannot
  have changed under it, so `removed` is a number rather than a race.
  `test_admin_in_the_room.py` is the realism half of the same claim, and it acts
  mid-song deliberately; both shapes exist because they catch different bugs.

Run under `--run-slow`; the profiles decide the size and `--party-profile` picks one.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from encore.domain import AlbumId, PlaybackOutcome, SongId
from encore.events import EventBus, PlaybackRecovered, SongFinished, SongQueued, SongStarted
from encore.repositories.library import LibraryStore
from encore.utilities.appliance import call_async
from tests.support.appliances import composed_appliance
from tests.support.http import Stream, running, started
from tests.support.mpv import FakeEngine
from tests.support.party_scenario import (
    QUEUE_KINDS,
    ActionKind,
    ChaosEvent,
    ChaosKind,
    CorpusAlbum,
    CorpusArtist,
    OperatorAction,
    OperatorKind,
    PartyCorpus,
    PartyPlan,
)

#: HTMX phones and plain browsers, as `controllers/queue.py` tells them apart.
HTMX = {"HX-Request": "true"}
BROWSER = {"accept": "text/html"}

#: The conductor's patience with a queue that will not drain. A bound turns "stuck"
#: into a named failure at the ledger; an unbounded loop turns it into a timeout
#: nobody can read (and `pytest-timeout` disagrees with you about which).
DRAIN_LIMIT = 60_000

#: The party's clients are the room: hundreds of simultaneous connections against
#: one ASGI app is the product, and httpx's default pool of 100 is a fixture limit
#: nobody chose. Unlimited connections, and a read timeout far above the slowest
#: measured page (5 ms p95, 143 ms worst, `test_http_latency.py`) so a slow request
#: fails the budget's own suite and not this one, by accident.
CLIENT_LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=None)
CLIENT_TIMEOUT = httpx.Timeout(30.0)


class PartyClock:
    """The party's time. The services read it; only the conductor advances it.

    Not a fiction: replacing `SystemClock` is what lets a minute of queueing happen in
    a fraction of a second of wall time while *inside* the party the supervisor's
    backoff ladder, the queue's wait estimates and history's timestamps all still tick
    by seconds.
    """

    def __init__(self) -> None:
        self.at = datetime(2026, 6, 1, 20, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def advance(self, *, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def corpus_from(store: LibraryStore) -> PartyCorpus:
    """Summarise a built library through the same store the Server reads.

    Read from the database rather than from the generator's memory so the plan and the
    appliance cannot disagree about a song that exists — `appliances.py:title_ids`
    makes the same argument about a hard-coded id, at party scale (SAPRS 14.2).
    """

    artists = tuple(CorpusArtist(int(a.id), a.name) for a in store.artists.all())
    albums: list[CorpusAlbum] = []
    songs: list[int] = []
    for album in store.albums.all():
        tracks = tuple(int(song.id) for song in store.songs.by_album(AlbumId(int(album.id))))
        songs.extend(tracks)
        albums.append(
            CorpusAlbum(
                album_id=int(album.id),
                title=album.title,
                song_ids=tracks,
                has_artwork=album.artwork_id is not None,
            )
        )
    return PartyCorpus(albums=tuple(albums), artists=artists, songs=tuple(sorted(set(songs))))


@dataclass
class GuestSim:
    """One simulated phone: an app to stream from, a stream to keep, tallies of both."""

    index: int
    app: Any
    has_stream: bool
    stream: Stream | None = None
    collector: asyncio.Task[None] | None = None
    frames: Counter[str] = field(default_factory=Counter)
    statuses: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    reconnects: int = 0
    pauses: int = 0
    first_frame_after_reconnect: str = ""

    def open_stream(self) -> Stream:
        self.stream = Stream(self.app, "/events")
        return self.stream

    async def collect(self) -> None:
        """Read the stream until cancelled, counting frames by name.

        A quiet stream is not a fault: `Stream.next` raises when nothing arrives in
        time, and between minutes the conductor's ticks are the only heartbeat, so the
        answer to a timeout is to ask again. What this loop never does is stop.
        """

        assert self.stream is not None
        stream = self.stream
        while True:
            try:
                frames = await stream.next(1, within=30.0)
            except AssertionError:
                frames = []
            for name, _ in frames:
                self.frames[name] += 1

    async def reconnect(self) -> None:
        """Hang up, and dial back in: the phone that walked into the garden (SAPRS 9.10)."""

        if self.collector is not None:
            self.collector.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.collector
        if self.stream is not None:
            await self.stream.close()
        self.reconnects += 1
        stream = self.open_stream()
        first = await stream.next(1)
        self.first_frame_after_reconnect = first[0][0] if first else ""
        self.frames[self.first_frame_after_reconnect] += 1
        self.stream = stream
        self.collector = asyncio.create_task(self.collect())

    async def pause(self) -> None:
        """Stop reading for a moment: the radio that slept through a fact (SAPRS 9.10)."""

        assert self.stream is not None
        self.stream.pause()
        self.pauses += 1
        await asyncio.sleep(0.2)
        await self.stream.resume()

    async def close(self) -> None:
        if self.collector is not None:
            self.collector.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.collector
        if self.stream is not None:
            await self.stream.close()


@dataclass
class BusLedger:
    """What actually happened, heard from the bus rather than inferred from requests.

    The handlers run on the appliance thread, inline with the publishes — the same
    seat the SSE fan-out and the statistics counters occupy — so `arrivals` is the
    queue's real order, not the gather's. That is what lets the FIFO assertion
    compare two facts rather than a fact and a hope.
    """

    arrivals: list[SongId] = field(default_factory=list)
    starts: list[SongId] = field(default_factory=list)
    finished: list[tuple[SongId, PlaybackOutcome]] = field(default_factory=list)
    recoveries: int = 0

    def subscribe(self, events: EventBus) -> list[Any]:
        return [
            events.subscribe(SongQueued, self._queued, name="party-arrivals"),
            events.subscribe(SongStarted, self._started, name="party-starts"),
            events.subscribe(SongFinished, self._finished, name="party-finishes"),
            events.subscribe(PlaybackRecovered, self._recovered, name="party-recoveries"),
        ]

    def _queued(self, event: SongQueued) -> None:
        self.arrivals.append(event.song_id)

    def _started(self, event: SongStarted) -> None:
        self.starts.append(event.song_id)

    def _finished(self, event: SongFinished) -> None:
        self.finished.append((event.song_id, event.reason.outcome))

    def _recovered(self, event: PlaybackRecovered) -> None:
        del event
        self.recoveries += 1

    @property
    def outcomes(self) -> Counter[PlaybackOutcome]:
        tally: Counter[PlaybackOutcome] = Counter()
        for _, outcome in self.finished:
            tally[outcome] += 1
        return tally


@dataclass
class OperatorSim:
    """The administrative surface, acting through its routes (SAPRS 12, AIG 14).

    Sign-in happens in `run_party`, through the same first-run form the e2e journey
    uses; what lives here is the pressing, counted per kind so the ledger can name
    the operator's share of every row that left the queue.
    """

    client: Any
    counters: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    removed: int = 0
    cleared: int = 0

    async def act(self, actions: Sequence[OperatorAction]) -> None:
        for action in actions:
            await self._one(action.kind)

    async def _one(self, kind: OperatorKind) -> None:
        if kind is OperatorKind.PAGE_DASHBOARD:
            await self._get("/admin/dashboard", kind)
        elif kind is OperatorKind.PAGE_QUEUE:
            await self._get("/admin/queue", kind)
        elif kind is OperatorKind.SKIP:
            await self._post("/admin/playback/skip", kind, panel="dashboard")
        elif kind is OperatorKind.PAUSE_RESUME:
            await self._post("/admin/playback/pause", kind, panel="dashboard")
            await self._post("/admin/playback/resume", kind, panel="dashboard")
        elif kind is OperatorKind.REMOVE:
            await self._remove_one()
        elif kind is OperatorKind.CLEAR:
            await self._clear()

    async def _get(self, path: str, kind: OperatorKind) -> Any:
        response = await self.client.get(path, headers=BROWSER)
        self.counters[kind.value] += 1
        if response.status_code != 200:
            self.errors.append(f"operator {kind.value} on {path}: {response.status_code}")
        return response

    async def _post(self, path: str, kind: OperatorKind, *, panel: str = "dashboard") -> Any:
        response = await self.client.post(path, params={"panel": panel}, headers=HTMX)
        self.counters[kind.value] += 1
        if response.status_code != 200:
            self.errors.append(f"operator {kind.value} on {path}: {response.status_code}")
        return response

    async def _remove_one(self) -> None:
        """Take one waiting request out — the page's action, by the row's own id.

        The middle of the line, not the end: removing the head is what a skip already
        exercises, and the renumbering that matters is the one behind a hole. Note what
        this does *not* do: `QueueService.remove` marks the row REMOVED and compacts
        the positions; it never deletes the row. Only `clear` deletes, which is why
        the report's conservation ledger counts them differently.
        """

        queue = (await self.client.get("/api/v1/queue")).json()
        waiting = [entry for entry in queue["up_next"] if entry.get("item_id") is not None]
        if not waiting:
            self.counters["remove-noop"] += 1
            return
        victim = waiting[len(waiting) // 2]
        await self._post(
            f"/admin/queue/{victim['item_id']}/remove", OperatorKind.REMOVE, panel="queue"
        )
        self.removed += 1

    async def _clear(self) -> None:
        queue = (await self.client.get("/api/v1/queue")).json()
        waiting = len(queue["up_next"]) + queue["more"]
        await self._post("/admin/queue/clear", OperatorKind.CLEAR, panel="queue")
        # The queue is still at this moment — the conductor's ordering, module
        # docstring — so the number the page would have reported is the number taken.
        self.cleared += waiting


@dataclass
class PartyReport:
    """The ledger: what the plan asked for, what the appliance did, and whether they agree."""

    plan: PartyPlan
    guests: list[GuestSim] = field(default_factory=list)
    ledger: BusLedger = field(default_factory=BusLedger)
    accepted_htmx: int = 0
    accepted_api: int = 0
    refused: int = 0
    errored: int = 0
    plays: int = 0
    kills: int = 0
    reconnects: int = 0
    pauses: int = 0
    queue_rows_after: int = 0
    active_rows_after: int = 0
    history_rows_after: int = 0
    wall_seconds: float = 0.0
    operator: OperatorSim | None = None

    @property
    def accepted(self) -> int:
        return self.accepted_htmx + self.accepted_api

    @property
    def requests(self) -> int:
        return self.accepted + self.refused + self.errored

    @property
    def guest_status(self) -> Counter[str]:
        tally: Counter[str] = Counter()
        for guest in self.guests:
            tally.update(guest.statuses)
        return tally

    def errors(self) -> list[str]:
        """Every complaint a guest or the operator raised, in one list.

        Asserted empty by the tests. A list rather than a counter because the #59
        lesson says the sentence is the point: "search for 'Album 0007' found no album
        called that" is actionable; "1 anomaly" is not.
        """

        found = [error for guest in self.guests for error in guest.errors]
        return found + (self.operator.errors if self.operator else [])

    def summary(self) -> str:
        outcomes = ", ".join(
            f"{outcome.value}={count}" for outcome, count in sorted(self.ledger.outcomes.items())
        )
        sentinel = self.guests[0].frames["SongQueued"] if self.guests else 0
        operator_counts = dict(self.operator.counters) if self.operator else {}
        return "\n".join(
            [
                f"party: {self.plan.profile_name}, {self.plan.guests} guests,"
                f" {self.plan.minutes} minutes ({self.wall_seconds:.1f}s wall)",
                f"  requests   made {self.plan.expected.guest_requests}"
                f" (queue-adds: accepted {self.accepted}, refused {self.refused}, errored {self.errored})",
                f"  outcomes   {outcomes or 'none'}",
                f"  playback   {self.plays} tracks ended, {self.kills} engine deaths,"
                f" {self.ledger.recoveries} recoveries",
                f"  operator   {operator_counts} (removed {self.operator.removed if self.operator else 0},"
                f" cleared {self.operator.cleared if self.operator else 0})",
                f"  streams    {self.reconnects} reconnects, {self.pauses} pauses;"
                f" sentinel saw {sentinel} SongQueued frames",
                f"  database   {self.queue_rows_after} queue rows, {self.active_rows_after} active,"
                f" {self.history_rows_after} history rows",
            ]
        )


class PartyRig:
    """The composed appliance as a party venue: built once, a party per `run` call.

    Public pieces a test reads directly: `engine` (the mpv doubles, for a test that
    wants to see what reached the player), `clock`, `appliance` (for DB-backed
    invariants), and `corpus` (the summary the plan was built from, so a failing FIFO
    assertion can name songs by title).
    """

    def __init__(
        self,
        *,
        library_db: Path,
        runtime_db: Path,
        artwork_dir: Path,
        music_dir: Path,
        corpus: PartyCorpus,
        admin_password: str,
        max_items: int = 200,
    ) -> None:
        self.admin_password = admin_password
        self.clock = PartyClock()
        self.engine = FakeEngine()
        self.appliance = composed_appliance(
            library_db=library_db,
            runtime_db=runtime_db,
            artwork_dir=artwork_dir,
            music_dir=music_dir,
            max_items=max_items,
            launcher=self.engine,
            clock=self.clock,
            admin_password=admin_password,
        )
        from encore.api.app import create_app  # here, not top level: app imports pull in the world

        self.app = create_app(self.appliance)
        self.corpus = corpus

    def close(self) -> None:
        """Release the databases. The lifespan already stopped the services (see `run`)."""

        self.appliance.stop()
        self.appliance.close()

    async def run(self, plan: PartyPlan) -> PartyReport:
        """Throw the planned party and return its ledger.

        The lifespan is entered once — `tests/support/http.py`'s argument: starting the
        same appliance twice would be a different program from the one that ships —
        which starts the appliance thread and the background tick task, and stops both
        on the way out; that is also why a rig runs exactly one party, and why
        `close()` afterwards is about files rather than services. The conductor adds
        the ticks a compressed minute needs, through the same seam.
        """

        wall = asyncio.get_running_loop().time()
        async with started(self.app, limits=CLIENT_LIMITS, timeout=CLIENT_TIMEOUT) as client:
            report = await self._party(client, plan)
        report.wall_seconds = asyncio.get_running_loop().time() - wall
        _tally(report)
        return report

    async def _party(self, client: Any, plan: PartyPlan) -> PartyReport:
        ledger = BusLedger()
        subscriptions = ledger.subscribe(self.appliance.events)
        streaming = plan.stream_clients
        guests = [
            GuestSim(index=index, app=self.app, has_stream=index < streaming)
            for index in range(plan.guests)
        ]
        for guest in guests:
            if guest.has_stream:
                guest.open_stream()
                guest.collector = asyncio.create_task(guest.collect())
        report = PartyReport(plan=plan, guests=guests, ledger=ledger)
        try:
            async with running(
                self.app, lifespan=False, limits=CLIENT_LIMITS, timeout=CLIENT_TIMEOUT
            ) as admin_client:
                login = await admin_client.post(
                    "/admin/login", data={"password": self.admin_password}
                )
                operator = OperatorSim(client=admin_client)
                if login.status_code not in (200, 303):
                    operator.errors.append(f"operator sign-in: {login.status_code}")
                report.operator = operator

                for minute in range(1, plan.minutes + 1):
                    await asyncio.gather(
                        *(
                            self._act(guests[action.guest], action, client)
                            for action in plan.actions_in(minute)
                        )
                    )
                    await self._chaos(plan.chaos_in(minute), guests, report)
                    await operator.act(plan.operator_in(minute))
                    report.plays += await self._drain(plan)
                    await self._heartbeat()

                report.plays += await self._empty_the_room()
        finally:
            for subscription in subscriptions:
                subscription.unsubscribe()
            for guest in guests:
                await guest.close()

        (
            report.queue_rows_after,
            report.active_rows_after,
            report.history_rows_after,
        ) = await call_async(self.appliance.appliance, self._counts)
        return report

    async def _act(self, guest: GuestSim, action: Any, client: Any) -> None:
        """Perform one planned guest action as the request its kind names."""

        match action.kind:
            case ActionKind.SEARCH_PAGE:
                response = await client.get("/search", params={"q": action.query})
                self._note(guest, action, response)
                if (
                    response.status_code == 200
                    and action.expect
                    and action.expect.lower() not in response.text.lower()
                ):
                    guest.errors.append(
                        f"guest {guest.index}: search page for {action.query!r} did not show it"
                    )
            case ActionKind.SEARCH_API:
                response = await client.get("/api/v1/search", params={"q": action.query})
                self._note(guest, action, response)
                if response.status_code == 200:
                    self._check_api_search(guest, action, response)
            case ActionKind.BROWSE_ALBUM:
                self._note(guest, action, await client.get(f"/albums/{action.subject}"))
            case ActionKind.BROWSE_ARTIST:
                self._note(guest, action, await client.get(f"/artists/{action.subject}"))
            case ActionKind.VIEW_UP_NEXT:
                self._note(guest, action, await client.get("/fragments/up-next", headers=HTMX))
            case ActionKind.ARTWORK:
                self._note(guest, action, await client.get(f"/artwork/album/{action.subject}"))
            case ActionKind.QUEUE_HTMX:
                self._note(
                    guest,
                    action,
                    await client.post(
                        "/queue",
                        data={"song_id": str(action.song)},
                        headers=HTMX,
                        follow_redirects=False,
                    ),
                )
            case ActionKind.QUEUE_API:
                self._note(
                    guest,
                    action,
                    await client.post("/api/v1/queue", params={"song_id": str(action.song)}),
                )

    def _note(self, guest: GuestSim, action: Any, response: Any) -> None:
        """Tally one response, and complain if a page answered wrong.

        Queue kinds are the tally's business (accept/refuse/error is a ledger question);
        every other kind has exactly one right answer — 200 — and a browse that 404s or
        an artwork that 500s is a guest in a broken room, which belongs in `errors()`
        beside the failed searches, not in a counter nobody asserts on.
        """

        guest.statuses[f"{action.kind.value}:{response.status_code}"] += 1
        if action.kind not in QUEUE_KINDS and response.status_code != 200:
            guest.errors.append(
                f"guest {guest.index}: {action.kind.value} answered {response.status_code}"
            )

    def _check_api_search(self, guest: GuestSim, action: Any, response: Any) -> None:
        """The API's answer must contain the thing the query named (SAPRS 9.6, 11.2).

        Checked for every API search, not a sample: an FTS regression that survives a
        unit test over seven rows is precisely what a 15,000-row party is for, and the
        only cheap detector is a few thousand exact-name queries that each demand their
        own name back.
        """

        body = response.json()
        expect = action.expect.lower()
        if action.query == "track":
            if not body["songs"]:
                guest.errors.append(f"guest {guest.index}: search for 'track' returned no songs")
            return
        albums = {album["title"].lower() for album in body["albums"]}
        artists = {artist["name"].lower() for artist in body["artists"]}
        songs = {
            song["album"]["title"].lower()
            for song in body["songs"]
            if song.get("album") and song["album"].get("title")
        }
        if expect not in albums and expect not in artists and expect not in songs:
            guest.errors.append(
                f"guest {guest.index}: search for {action.query!r} did not answer itself"
            )

    async def _chaos(
        self, events: Sequence[ChaosEvent], guests: list[GuestSim], report: PartyReport
    ) -> None:
        """The planned faults, at the minute the plan put them.

        The engine death crosses the same seam a request crosses (`call_async`),
        because `engine.mpv` is what the appliance thread's supervisor polls and the
        module docstring's first rule is that the conductor is HTTP-shaped. The stream
        faults are the guest's own object doing its own hang-up and dial-tone; the
        pause is the publisher's backpressure test at party scale.
        """

        for event in events:
            if event.kind is ChaosKind.MPV_KILL:
                report.kills += 1
                await call_async(self.appliance.appliance, self.engine.mpv.crash)
            elif event.kind is ChaosKind.SSE_RECONNECT:
                report.reconnects += 1
                await guests[event.guest].reconnect()
            elif event.kind is ChaosKind.SSE_PAUSE:
                report.pauses += 1
                await guests[event.guest].pause()

    async def _drain(self, plan: PartyPlan) -> int:
        """End tracks until the room's queue is back to the policy's watermark.

        One submit per play, on the appliance thread: mark the current track ended, run
        one tick — which settles it, advances the queue and loads the next song,
        ADR-011's whole causal chain — and advance the party's clock one tick's worth
        of seconds. Running out of the bound is not a feature: a queue that never
        drains is exactly the bug this suite exists to catch, and it will show up as a
        ledger that fails loudly downstream.
        """

        plays = 0

        def one_play() -> bool:
            if self.appliance.queue.length <= plan.conductor.low_watermark:
                return False
            self.engine.mpv.properties["eof-reached"] = True
            self.appliance.tick_once()
            return True

        while plays < plan.conductor.max_plays_per_minute and await call_async(
            self.appliance.appliance, one_play
        ):
            self.clock.advance(seconds=plan.conductor.seconds_per_tick)
            plays += 1
        return plays

    async def _heartbeat(self) -> None:
        """One tick to close a minute: progress frames, health aggregation, time passing."""

        await call_async(self.appliance.appliance, self.appliance.tick_once)
        self.clock.advance(seconds=1.0)

    async def _empty_the_room(self) -> int:
        """The party is over; let the queue finish, so the ledger can close."""

        plays = 0

        def one_play() -> bool:
            if self.appliance.queue.length == 0:
                return False
            self.engine.mpv.properties["eof-reached"] = True
            self.appliance.tick_once()
            return True

        while plays < DRAIN_LIMIT and await call_async(self.appliance.appliance, one_play):
            self.clock.advance(seconds=1.0)
            plays += 1
        return plays

    def _counts(self) -> tuple[int, int, int]:
        """(rows, active, history) — the database's own statement of the party.

        Read on the appliance thread inside the run, so the ledger closes against the
        same rows the last guest's fact was published from, not a snapshot some
        teardown took later.
        """

        with self.appliance.runtime_store.unit_of_work() as work:
            rows = work.queue.count()
            active = len(work.queue.active())
            history = len(work.history.recent(limit=1_000_000))
        return rows, active, history


def _tally(report: PartyReport) -> None:
    """Flatten every guest's per-kind statuses into the report's buckets.

    A queue-add that answered 200/201 was accepted — the fragment and the JSON both
    confirm in their own shape; a 409 is SAPRS 8.4's refusal, which *is* an answer;
    anything else is a guest standing in a room where something is broken, and it
    raises a complaint by name in the same breath.
    """

    for key, count in report.guest_status.items():
        kind, _, status = key.partition(":")
        if kind not in (ActionKind.QUEUE_HTMX.value, ActionKind.QUEUE_API.value):
            continue
        code = int(status)
        if code in (200, 201):
            if kind == ActionKind.QUEUE_HTMX.value:
                report.accepted_htmx += count
            else:
                report.accepted_api += count
        elif code == 409:
            report.refused += count
        else:
            report.errored += count
