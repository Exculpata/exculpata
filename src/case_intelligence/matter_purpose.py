"""Validation for optional human-authored matter orientation."""
import unicodedata

from .store_records import WorkspaceProblem

OBJECTIVE_CHARS, OBJECTIVE_BYTES = 500, 1024
BACKGROUND_CHARS, BACKGROUND_BYTES = 10000, 24000


class MatterPurposeConflict(WorkspaceProblem):
    pass


def validate_text(value, label, characters, byte_limit):
    if not isinstance(value, str):
        raise WorkspaceProblem(f'{label} must be plain text; use an empty string to clear it.')
    if len(value) > characters:
        raise WorkspaceProblem(f'{label} must be at most {characters:,} characters and {byte_limit:,} UTF-8 bytes.')
    try:
        encoded = value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise WorkspaceProblem(f'{label} must be valid UTF-8 text.') from exc
    if len(encoded) > byte_limit:
        raise WorkspaceProblem(f'{label} must be at most {characters:,} characters and {byte_limit:,} UTF-8 bytes.')
    if any(unicodedata.category(char) == 'Cc' and char not in '\r\n\t' for char in value):
        raise WorkspaceProblem(f'{label} contains unsupported control characters.')
    return value  # Preserve whitespace, Unicode and line endings exactly.
