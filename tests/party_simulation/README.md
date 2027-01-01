# tests/party_simulation

The suite required by SAPRS 14.11: a realistic party, replayed automatically.

Baseline profile (SAPRS 14.11):

- 40 simultaneous simulated guests
- 15,000-song library
- continuous searching, artist/album browsing, song queueing
- playback progression and SSE updates
- administrative activity in the background
- one hour of wall-clock duration

## Load profiles

`profiles/*.toml` holds the standard profiles from SAPRS 14.12. A profile is
test data, not appliance configuration — nothing in `apps/` or `encore/` reads
it.

| Profile           | Guests | Intent                |
| ----------------- | ------ | --------------------- |
| `small_gathering` | 5      | smoke, nightly        |
| `house_party`     | 25     | default working set   |
| `large_party`     | 50     | weekly                |
| `stress`          | 100+   | pre-release           |
| `baseline`        | 40     | SAPRS 14.11 reference |

Run a specific profile:

```bash
pytest tests/party_simulation --run-slow \
  --party-profile tests/party_simulation/profiles/stress.toml
```

## Status

The driver landed with milestone 16 (AIG 21), and this directory now holds both halves of
the claim:

- `test_queue_and_playback.py` and `test_admin_in_the_room.py` run **bounded** parties —
  minutes of the baseline profile's rates against the real queue, playback state machine
  and both databases, below the web layer. They are the files that argue *what* a closed
  ledger is, in seven tracks' worth of vocabulary.
- `test_party_simulation.py` runs the profiles themselves, over HTTP and SSE, against the
  composed appliance and a fixture-built 15,000-song `library.db`: `profile.guests`
  concurrent clients each holding an `/events` stream, the operator acting through the
  admin routes, reconnects and sleeps on the streams, and engine deaths on the schedule
  `chaos:` declares. The conservation, ordering and SSE-equality assertions are the
  milestone: 40 guests, an hour compressed, everything below the requests real.

The scenario planner (`tests/support/party_scenario.py`) and the executor
(`tests/support/party_sim.py`) live in `tests/support/`, so the bounded files and the
full party share one ledger vocabulary. A new load experiment is a profile file and a
`--party-profile` flag; raising MINUTES is no longer the whole job — it is one field.
