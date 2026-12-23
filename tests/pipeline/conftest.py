"""The furnished test room, filmed and built once for all tests that need a finished room."""

import shutil

import pytest


@pytest.fixture(scope="session")
def built_once(tmp_path_factory):
    from pipeline.live.scene import build
    from tests.pipeline.rooms import record, walk
    folder = tmp_path_factory.mktemp("room")
    session = record(folder / "capture", walk(60))
    return build(session, folder / "site", polish=0, exact=False, log=lambda text: None)


@pytest.fixture
def room(built_once, tmp_path):
    """A copy that a test may change: the scene folder inside a site."""
    shutil.copytree(built_once.parent.parent, tmp_path / "site")
    return tmp_path / "site" / "round2" / built_once.name
