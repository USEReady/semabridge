"""Unit tests for usable_account_id credential preference and fallback."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

from semabridge.api.account_access import usable_account_id
from semabridge.api.deps import RequestActor
from semabridge.spi import RunCredentials


class _FakeSettings:
    def __init__(
        self,
        accounts: List[Dict[str, Any]],
        creds_by_id: Dict[str, Tuple[Dict[str, Any], RunCredentials]],
    ) -> None:
        self._accounts = accounts
        self._creds_by_id = creds_by_id

    def list_accounts(self, tenant_id: str = "default") -> List[Dict[str, Any]]:
        return list(self._accounts)

    def resolve_account_credentials(
        self, account_id: str, tenant_id: str = "default"
    ) -> Tuple[Dict[str, Any], RunCredentials]:
        return self._creds_by_id[account_id]


def _actor(user_id: str = "user-a", tenant_id: str = "t1") -> RequestActor:
    return RequestActor(
        user_id=user_id,
        tenant_id=tenant_id,
        display_name="User A",
        provider="local",
        creds=RunCredentials(),
    )


def test_usable_account_id_prefers_account_with_credentials_over_empty_env() -> None:
    settings = _FakeSettings(
        accounts=[
            {"account_id": "acc-env-target", "name": "Env", "plugin_id": "target_db", "owner": "user-a"},
            {"account_id": "acc-keypair-target", "name": "Keypair", "plugin_id": "target_db", "owner": "user-a"},
        ],
        creds_by_id={
            "acc-env-target": ({"account": "acct1", "user": "svc"}, RunCredentials()),
            "acc-keypair-target": (
                {"account": "acct1", "user": "svc"},
                RunCredentials(private_key_pem="---KEY---"),
            ),
        },
    )
    container = SimpleNamespace(settings=settings)
    assert usable_account_id(container, _actor(), ["target_db"]) == "acc-keypair-target"


def test_usable_account_id_falls_back_to_first_manageable_when_no_secrets() -> None:
    settings = _FakeSettings(
        accounts=[
            {"account_id": "acc-other-owner", "name": "Other", "plugin_id": "target_db", "owner": "user-b"},
            {"account_id": "acc-empty-first", "name": "First", "plugin_id": "target_db", "owner": "user-a"},
            {"account_id": "acc-empty-second", "name": "Second", "plugin_id": "target_db", "owner": "user-a"},
        ],
        creds_by_id={
            "acc-other-owner": ({}, RunCredentials(password="secret")),
            "acc-empty-first": ({}, RunCredentials()),
            "acc-empty-second": ({}, RunCredentials()),
        },
    )
    container = SimpleNamespace(settings=settings)
    assert usable_account_id(container, _actor(), ["target_db"]) == "acc-empty-first"
