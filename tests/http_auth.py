"""Sign existing HTTP fixtures into an isolated account; endpoint tests cover login itself."""

from accounts import AccountStore


def sign_in_fixture(http):
    store = AccountStore(http.database)
    http.account_store = store
    result = store.register("fixture_user", "fixture-password")
    cookie = f"asset_tracker_session_{http.server_port}=" + result["token"]
    return cookie, result["user"], store.database_for(result["user"]["id"])
