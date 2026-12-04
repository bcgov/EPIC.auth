# Copyright © 2026 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for the admin checks on access changes."""
from unittest.mock import MagicMock, patch

import pytest
import requests
from flask import Flask, g

from auth_api.config import _split_pairs
from auth_api.exceptions import PermissionDeniedError, ResourceNotFoundError
from auth_api.services.authorization_service import AuthorizationService
from auth_api.services.user_service import UserService


GROUPS = [
    {"id": "track", "name": "TRACK", "path": "/TRACK", "subGroupCount": 2},
    {"id": "track-user", "name": "USER", "path": "/TRACK/USER", "parentId": "track"},
    {"id": "track-admin", "name": "INSTANCE_ADMIN", "path": "/TRACK/INSTANCE_ADMIN", "parentId": "track"},
    {"id": "centre", "name": "CENTRE", "path": "/CENTRE", "subGroupCount": 1},
    {"id": "centre-super", "name": "SUPER_USER", "path": "/CENTRE/SUPER_USER", "parentId": "centre"},
    {"id": "submit", "name": "SUBMIT", "path": "/SUBMIT", "subGroupCount": 1},
    {"id": "submit-lead", "name": "OPS_TEAM_LEAD", "path": "/SUBMIT/OPS_TEAM_LEAD", "parentId": "submit"},
]

SUBMIT_CLIENT = "submit-service-account"


@pytest.mark.parametrize(("setting", "expected"), [
    ("submit-service-account:SUBMIT", {"submit-service-account": ["SUBMIT"]}),
    (" a:SUBMIT , a:/CONDITION-REPO/ ,b:TRACK", {"a": ["SUBMIT", "CONDITION-REPO"], "b": ["TRACK"]}),
    ("no-app,:SUBMIT,,", {}),
    (None, {}),
])
def test_service_client_setting_is_parsed(setting, expected):
    """Service client setting is parsed."""
    assert _split_pairs(setting) == expected


@pytest.fixture()
def app():
    """Return a bare Flask app with the admin check settings."""
    _app = Flask(__name__)
    _app.config.update(
        TESTING=True,
        ADMIN_GROUP_PATHS=["COMPLIANCE/SUPERUSER", "COMPLIANCE/ADMIN", "TRACK/INSTANCE_ADMIN"],
        SUPER_ADMIN_GROUP_PATH="CENTRE/SUPER_USER",
        SUPER_ADMIN_NO_GRANT_APPS=["COMPLIANCE"],
        SERVICE_CLIENT_APPS={SUBMIT_CLIENT: ["SUBMIT"]},
    )
    with _app.app_context():
        yield _app


@pytest.fixture()
def caller_groups(app):  # pylint: disable=redefined-outer-name,unused-argument
    """Mock the caller's group lookup; set return_value to choose the groups."""
    with patch("auth_api.services.authorization_service.KeycloakService") as mock_kc:
        mock_kc.get_user_groups_by_username.return_value = []
        g.token_info = {"sub": "caller-id", "preferred_username": "caller@idir", "azp": "epic-centre"}
        g.app_name = None
        yield mock_kc.get_user_groups_by_username


def _member_of(caller_groups, *paths):
    caller_groups.return_value = [{"path": f"/{path}"} for path in paths]


class TestAdministers:
    """Which apps the caller may change memberships of."""

    def test_app_admin_administers_only_their_app(self, app, caller_groups):
        """App admin administers only their app."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        assert AuthorizationService.administers("TRACK")
        assert not AuthorizationService.administers("SUBMIT")
        assert not AuthorizationService.administers("CENTRE")

    def test_member_of_a_non_admin_group_administers_nothing(self, app, caller_groups):
        """Member of a non admin group administers nothing."""
        _member_of(caller_groups, "TRACK/USER")

        assert not AuthorizationService.administers("TRACK")

    def test_any_of_an_apps_admin_groups_counts(self, app, caller_groups):
        """Any of an apps admin groups counts."""
        _member_of(caller_groups, "COMPLIANCE/ADMIN")

        assert AuthorizationService.administers("COMPLIANCE", granting=True)

    def test_super_admin_administers_every_app(self, app, caller_groups):
        """Super admin administers every app."""
        _member_of(caller_groups, "CENTRE/SUPER_USER")

        assert AuthorizationService.administers("TRACK", granting=True)
        assert AuthorizationService.administers("CENTRE", granting=True)

    def test_super_admin_may_remove_but_not_grant_no_grant_apps(self, app, caller_groups):
        """Super admin may remove but not grant no grant apps."""
        _member_of(caller_groups, "CENTRE/SUPER_USER")

        assert AuthorizationService.administers("COMPLIANCE", granting=False)
        assert not AuthorizationService.administers("COMPLIANCE", granting=True)

    def test_caller_groups_are_read_by_token_subject_once_per_request(self, app, caller_groups):
        """Caller groups are read by token subject once per request."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        AuthorizationService.administers("TRACK")
        AuthorizationService.administers("SUBMIT")

        caller_groups.assert_called_once_with(None, "caller-id")

    def test_token_without_subject_administers_nothing(self, app, caller_groups):
        """Token without subject administers nothing."""
        g.token_info = {"preferred_username": "caller@idir"}

        assert not AuthorizationService.administers("TRACK")
        caller_groups.assert_not_called()

    def test_failed_group_lookup_administers_nothing(self, app, caller_groups):
        """Failed group lookup administers nothing."""
        caller_groups.side_effect = requests.HTTPError("404 Not Found")

        assert not AuthorizationService.administers("TRACK")


def _as_service_account_of(client):
    g.token_info = {"sub": "service-account-id", "azp": client, "preferred_username": f"service-account-{client}"}


class TestServiceClients:
    """A listed backend client acting as itself, the way Submit calls EPIC.auth."""

    def test_listed_client_administers_only_its_apps(self, app, caller_groups):
        """Listed client administers only its apps."""
        _as_service_account_of(SUBMIT_CLIENT)

        assert AuthorizationService.administers("SUBMIT", granting=True)
        assert not AuthorizationService.administers("TRACK")
        assert not AuthorizationService.administers("CENTRE")

    def test_person_signed_in_through_a_listed_client_gets_nothing_from_it(self, app, caller_groups):
        """Only the client's service account is trusted, not a person's token issued to that client."""
        g.token_info = {"sub": "caller-id", "azp": SUBMIT_CLIENT, "preferred_username": "caller@idir"}

        assert not AuthorizationService.administers("SUBMIT")

    def test_unlisted_client_administers_nothing(self, app, caller_groups):
        """Unlisted client administers nothing."""
        _as_service_account_of("some-other-client")

        assert not AuthorizationService.administers("SUBMIT")

    def test_listed_client_is_not_a_super_admin(self, app, caller_groups):
        """Listed client is not a super admin."""
        _as_service_account_of(SUBMIT_CLIENT)

        with pytest.raises(PermissionDeniedError):
            AuthorizationService.ensure_super_admin("remove bob@idir from all groups")


class TestDecision:
    """Refusing and allowing, each logged with the caller."""

    def test_refusal_raises_and_is_logged(self, app, caller_groups, caplog):
        """Refusal raises and is logged."""
        with pytest.raises(PermissionDeniedError):
            AuthorizationService.ensure_app_admin("add bob@idir to /TRACK/USER", "/TRACK/USER")

        assert "Refused caller@idir via epic-centre to add bob@idir to /TRACK/USER" in caplog.text

    def test_allowed_change_is_logged_with_the_caller(self, app, caller_groups, caplog):
        """Allowed change is logged with the caller."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")
        app.logger.setLevel("INFO")

        AuthorizationService.ensure_app_admin("add bob@idir to /TRACK/USER", "/TRACK/USER")

        assert "Allowed caller@idir via epic-centre to add bob@idir to /TRACK/USER" in caplog.text


@pytest.fixture()
def keycloak():
    """Mock Keycloak for UserService."""
    with patch("auth_api.services.user_service.KeycloakService") as mock_kc:
        mock_kc.get_groups.return_value = [group for group in GROUPS if "parentId" not in group]
        mock_kc.get_sub_groups.side_effect = lambda parent_id: [
            group for group in GROUPS if group.get("parentId") == parent_id
        ]
        mock_kc.update_user_group.return_value = MagicMock(status_code=204)
        yield mock_kc


class TestUserServiceChecks:
    """Each change is refused before Keycloak is touched."""

    def test_grant_refused_for_admin_of_another_app(self, app, caller_groups, keycloak):
        """Grant refused for admin of another app."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(PermissionDeniedError):
            UserService.update_user_group("bob@idir", {"app_name": "CENTRE", "group_name": "SUPER_USER"})

        keycloak.update_user_group.assert_not_called()

    def test_grant_allowed_for_the_apps_admin(self, app, caller_groups, keycloak):
        """Grant allowed for the apps admin."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        UserService.update_user_group("bob@idir", {"app_name": "TRACK", "group_name": "USER"})

        keycloak.update_user_group.assert_called_once_with("bob@idir", "track-user")

    def test_check_follows_the_app_id_header_to_the_group_changed(self, app, caller_groups, keycloak):
        """The App-Id header outranks the body's app_name, so the check must follow it too."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")
        g.app_name = "CENTRE"

        with pytest.raises(PermissionDeniedError):
            UserService.update_user_group("bob@idir", {"app_name": "TRACK", "group_name": "SUPER_USER"})

        keycloak.update_user_group.assert_not_called()

    def test_grant_to_unknown_group_is_not_found(self, app, caller_groups, keycloak):
        """Grant to unknown group is not found."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(ResourceNotFoundError, match="doesn't exist"):
            UserService.update_user_group("bob@idir", {"app_name": "TRACK", "group_name": "NOPE"})

    def test_named_group_is_checked_against_the_group_found(self, app, caller_groups, keycloak):
        """A bare group name resolves anywhere in the tree; the check uses where it resolved."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(PermissionDeniedError):
            UserService.assign_user_to_named_group("bob@idir", "SUPER_USER")

        keycloak.update_user_group.assert_not_called()

    def test_submit_assigns_its_own_sub_group(self, app, caller_groups, keycloak):
        """Submit's call: PUT /users/<user>/groups/SUBMIT?sub_group_name=OPS_TEAM_LEAD as its service account."""
        _as_service_account_of(SUBMIT_CLIENT)

        UserService.assign_user_to_named_group("bob@idir", "SUBMIT", "OPS_TEAM_LEAD")

        keycloak.update_user_group.assert_called_once_with("bob@idir", "submit-lead")

    def test_submit_client_refused_another_apps_group(self, app, caller_groups, keycloak):
        """Submit passes a staff role's group through, so another app's group must be refused here."""
        _as_service_account_of(SUBMIT_CLIENT)

        with pytest.raises(PermissionDeniedError):
            UserService.assign_user_to_named_group("bob@idir", "TRACK", "INSTANCE_ADMIN")

        keycloak.update_user_group.assert_not_called()

    def test_remove_refused_for_admin_of_another_app(self, app, caller_groups, keycloak):
        """Remove refused for admin of another app."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(PermissionDeniedError):
            UserService.delete_user_group("bob@idir", "CENTRE", True, {"app_name": "CENTRE"})

        keycloak.delete_user_group.assert_not_called()

    def test_remove_from_all_groups_needs_super_admin(self, app, caller_groups, keycloak):
        """Remove from all groups needs super admin."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(PermissionDeniedError):
            UserService.delete_all_user_groups("bob@idir")

        keycloak.delete_user_group.assert_not_called()

    def test_user_update_needs_super_admin(self, app, caller_groups, keycloak):
        """User update needs super admin."""
        _member_of(caller_groups, "TRACK/INSTANCE_ADMIN")

        with pytest.raises(PermissionDeniedError):
            UserService.update_user_by_username("bob@idir", {"enabled": False})

        keycloak.dangerously_overwrite_all_user_data.assert_not_called()

    def test_user_update_allowed_for_super_admin(self, app, caller_groups, keycloak):
        """User update allowed for super admin."""
        _member_of(caller_groups, "CENTRE/SUPER_USER")
        keycloak.get_user_by_username.return_value = {"id": "bob-id", "username": "bob@idir", "enabled": True}

        UserService.update_user_by_username("bob@idir", {"enabled": False})

        keycloak.dangerously_overwrite_all_user_data.assert_called_once_with(
            "bob-id", {"id": "bob-id", "username": "bob@idir", "enabled": False}
        )
