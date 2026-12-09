"""Three-mode auth & signed offline entitlement lease support for mediar."""
from studio.auth.entitlement import (
    GATED_PRODUCTION_TOOLS,
    MODE_ALLOWED_PLANS,
    VALID_MODES,
    auth_dir,
    check_tool_entitlement,
    default_lease_path,
    refresh_lease_from_gateway,
    resolve_entitlement,
    sign_lease_ed25519,
    sign_lease_hmac,
    verify_lease_document,
)

__all__ = [
    "GATED_PRODUCTION_TOOLS",
    "MODE_ALLOWED_PLANS",
    "VALID_MODES",
    "auth_dir",
    "check_tool_entitlement",
    "default_lease_path",
    "refresh_lease_from_gateway",
    "resolve_entitlement",
    "sign_lease_ed25519",
    "sign_lease_hmac",
    "verify_lease_document",
]
