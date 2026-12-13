"""Record limits and identifiers shared by control-store repositories."""
import re

_SOURCE_COLLECTION = re.compile(r"^source-collection-[0-9a-f]{32}$")
_SOURCE_SET = re.compile(r"^source-set-[0-9a-f]{32}$")
AUTOMATIC_DISCOVERY_PRINCIPAL = "system-automatic-discovery"
MATTER_ACTIVITY_KINDS = ("source", "conversation", "notebook", "analysis", "report")
MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS = 3
