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
"""Admin checks on the caller before EPIC.auth changes anyone's access.

Groups come from Keycloak on each request, not the token, so removing an admin takes effect at once.
"""
import requests
from flask import current_app, g

from auth_api.exceptions import PermissionDeniedError

from .keycloak import KeycloakService


def app_of(group_path: str) -> str:
    """Return the top-level group of a path, e.g. "TRACK" for "/TRACK/USER"."""
    return group_path.strip("/").split("/", 1)[0]


class AuthorizationService:
    """Decide whether the caller may change another user's access."""

    @staticmethod
    def _caller_group_paths() -> set:
        """Return the caller's group paths, without leading slashes, read once per request."""
        if "caller_group_paths" not in g:
            user_id = (g.get("token_info") or {}).get("sub")
            groups = []
            if user_id:
                try:
                    groups = KeycloakService.get_user_groups_by_username(None, user_id)
                except requests.HTTPError as err:
                    # Fail closed: no groups, no admin rights
                    current_app.logger.warning("Could not read the caller's groups: %s", err)
            g.caller_group_paths = {group.get("path", "").strip("/") for group in groups}
        return g.caller_group_paths

    @staticmethod
    def _service_client_apps() -> list:
        """Return the apps a listed client's service account may change; empty for anyone else."""
        claims = g.get("token_info") or {}
        client = claims.get("azp") or ""
        # Keycloak names it "service-account-<client id>"; people signed in through the client don't match
        if str(claims.get("preferred_username") or "").lower() != f"service-account-{client}".lower():
            return []
        return current_app.config["SERVICE_CLIENT_APPS"].get(client, [])

    @classmethod
    def is_super_admin(cls) -> bool:
        """Return True if the caller is in the super admin group."""
        return current_app.config["SUPER_ADMIN_GROUP_PATH"] in cls._caller_group_paths()

    @classmethod
    def administers(cls, app_name: str, granting: bool = False) -> bool:
        """Return True if the caller may change memberships of app_name's groups."""
        if app_name in cls._service_client_apps():
            return True
        if cls.is_super_admin():
            if not (granting and app_name in current_app.config["SUPER_ADMIN_NO_GRANT_APPS"]):
                return True
        caller_paths = cls._caller_group_paths()
        return any(
            path in caller_paths
            for path in current_app.config["ADMIN_GROUP_PATHS"]
            if app_of(path) == app_name
        )

    @classmethod
    def ensure_app_admin(cls, change: str, group_path: str, granting: bool = False):
        """Refuse the change unless the caller administers the group's app."""
        app_name = app_of(group_path)
        cls._decide(cls.administers(app_name, granting), change, f"You are not an admin of {app_name}.")

    @classmethod
    def ensure_super_admin(cls, change: str):
        """Refuse the change unless the caller is a super admin."""
        cls._decide(cls.is_super_admin(), change, "Only a super admin can do this.")

    @staticmethod
    def _decide(allowed: bool, change: str, refusal: str):
        """Log who asked for the change, then refuse it unless allowed."""
        claims = g.get("token_info") or {}
        caller = f"{claims.get('preferred_username')} via {claims.get('azp')}"
        if allowed:
            current_app.logger.info("Allowed %s to %s", caller, change)
            return
        current_app.logger.warning("Refused %s to %s", caller, change)
        raise PermissionDeniedError(refusal)
