"""Login result and staff-safe error shared by OIDC callbacks and case exit."""
from dataclasses import dataclass
from .store_records import WorkspaceProblem


class OidcAuthenticationError(WorkspaceProblem):
    """A staff-safe OIDC failure with no provider token or claim content."""


@dataclass(frozen=True)
class OidcLoginStart:
    authorization_url: str
    state: str
