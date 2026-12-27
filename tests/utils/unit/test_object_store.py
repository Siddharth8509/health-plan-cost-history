"""Object storage answers 200 to a delete even when some files stay. That must not go unnoticed."""

import pytest

from src.utils import object_store
from src.utils.object_store import StoredFile


class Client:
    def __init__(self, *failed):
        self.failed = failed

    def delete_objects(self, **_):
        return {"Errors": [{"Key": k, "Code": "AccessDenied"} for k in self.failed]} if self.failed else {}


@pytest.fixture
def storage(monkeypatch):
    def use(client):
        monkeypatch.setattr(object_store, "client", lambda: client)
        monkeypatch.setattr(object_store, "list_files", lambda *_: [StoredFile("hr/a", "", 1)])

    return use


def test_a_file_that_can_not_be_deleted_is_an_error(storage):
    storage(Client("hr/a"))
    with pytest.raises(RuntimeError, match=r"hr/a.*AccessDenied"):
        object_store.delete_prefix("hr/", "landing")


def test_deleted_files_are_counted(storage):
    storage(Client())
    assert object_store.delete_prefix("hr/", "landing") == 1
