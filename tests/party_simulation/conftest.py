"""Party Simulation fixtures: the selected profile and the 15,000-song corpus (SAPRS 14.11, 14.9).

The corpus is the milestone's promise, and it is built the way every other library in
this repository is built: synthetic files through `tests/support/media.py`, published
by one real `encore-builder` run (`apps/builder/pipeline.py`), read back through
`LibraryStore`. Nothing here writes a `library.db` by hand — the point of milestone 16
is a party the product could not survive being faked at.

Package scope: the suite pays about fifty seconds of generation and one build (measured
on the reference Pi 4: 14 s to write 15,000 containers, 35 s to build), and every party
in the directory runs against the same published file through its own `runtime.db`.
The numbers come from the profile's `[library]` section — artists and albums included,
which is the half of #52's lesson that lived in this suite's own data: the keys were
declared in every TOML and read by nobody until now.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from apps.builder.pipeline import BuildOptions, run
from encore.repositories.library import open_library
from tests.support.media import AlbumSpec, cover_image, generate_albums
from tests.support.party_profiles import PartyProfile, load_profile
from tests.support.party_scenario import PartyCorpus
from tests.support.party_sim import PartyRig, corpus_from

#: What the operator sets on the first-run page, before the first guest arrives.
#: Named in the open on purpose (the `allowlist` marker keeps `detect-secrets` calm):
#: a party simulation whose credential is a secret is a simulation nobody can debug.
ADMIN_PASSWORD = "the password for the venue's operator"  # pragma: allowlist secret


@dataclass(frozen=True, slots=True)
class PartyLibrary:
    """The published corpus, and the files a rig needs to point at it."""

    music_dir: Path
    library_db: Path
    artwork_dir: Path
    songs: int
    albums: int
    artists: int


@pytest.fixture(scope="session")
def party_profile(pytestconfig: pytest.Config) -> PartyProfile:
    """The profile selected by `--party-profile` (SAPRS 14.12).

    Session scope: every party in a run is the same party, and two profiles in one
    command would mean two corpus builds nobody asked for.
    """

    return load_profile(Path(str(pytestconfig.getoption("--party-profile"))))


@pytest.fixture(scope="package")
def party_library(
    party_profile: PartyProfile, tmp_path_factory: pytest.TempPathFactory
) -> PartyLibrary:
    """One Builder run over the library the profile itself declared."""

    profile = party_profile
    music = tmp_path_factory.mktemp("party-music")
    specs = album_specs(profile.library_songs, profile.library_albums, profile.library_artists)
    generate_albums(specs, music)
    home = tmp_path_factory.mktemp("party-home")
    options = BuildOptions(
        music_dir=music,
        library_db=home / "library.db",
        artwork_dir=home / "artwork",
        temp_dir=home / "builder",
        library_version="party",
    )
    report = run(options)
    assert report.songs == profile.library_songs, "the corpus fixture is not the profile's library"
    return PartyLibrary(
        music_dir=music,
        library_db=options.library_db,
        artwork_dir=options.artwork_dir,
        songs=report.songs,
        albums=profile.library_albums,
        artists=profile.library_artists,
    )


def album_specs(songs: int, albums: int, artists: int) -> list[AlbumSpec]:
    """`songs` tracks across `albums` albums by `artists` artists, one artist's name per row.

    The shapes matter more than the sizes: every album needs at least one track
    (validation would otherwise say so), the artist mapping must actually reach all
    `artists` names, and one in three albums carries the *same* embedded JPEG, because
    an artwork cache with 400 references and one asset is what #51 proved a build has
    to survive.
    """

    base, remainder = divmod(songs, albums)
    if base < 1:
        raise ValueError(f"{songs} songs cannot fill {albums} albums")
    image = cover_image(size=96)
    specs: list[AlbumSpec] = []
    for album in range(albums):
        artist = album * artists // albums
        specs.append(
            AlbumSpec.with_tracks(
                f"Artist {artist:04d}",
                f"Album {album:04d}",
                count=base + (1 if album < remainder else 0),
                duration_seconds=1.0,
                artwork=image if album % 3 == 0 else None,
            )
        )
    return specs


@pytest.fixture(scope="package")
def party_corpus(party_library: PartyLibrary) -> PartyCorpus:
    """The built library, summarised once for every plan and rig in the suite.

    Read through `LibraryStore` rather than from the generator's memory, so a plan and
    a running appliance cannot disagree about a song that exists (SAPRS 14.2's "the
    fixture is the pipeline", said at the corpus boundary).
    """

    store = open_library(party_library.library_db)
    try:
        return corpus_from(store)
    finally:
        store.close()


@pytest.fixture
def party_rig_factory(
    party_library: PartyLibrary, party_corpus: PartyCorpus, tmp_path: Path
) -> Iterator[Callable[..., PartyRig]]:
    """Build rigs over the shared corpus, each with its own `runtime.db`.

    A factory rather than a single rig because the bounded scenarios disagree about
    the ceiling on purpose (SAPRS 8.4's refusal is one party's weather and another
    test's whole subject), and a rig that could not be configured differently from
    the default would make that a secret shared between two files.
    """

    made: list[PartyRig] = []

    def make(*, max_items: int = 200) -> PartyRig:
        rig = PartyRig(
            library_db=party_library.library_db,
            runtime_db=tmp_path / f"runtime-{len(made)}.db",
            artwork_dir=party_library.artwork_dir,
            music_dir=party_library.music_dir,
            corpus=party_corpus,
            admin_password=ADMIN_PASSWORD,
            max_items=max_items,
        )
        made.append(rig)
        return rig

    yield make
    for rig in made:
        rig.close()


@pytest.fixture
def party_rig(party_rig_factory: Callable[..., PartyRig]) -> PartyRig:
    """The shipped ceiling: `queue.max_items` as SAPRS 8.4 draws a big party."""

    return party_rig_factory()
