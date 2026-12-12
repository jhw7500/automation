"""Sample implementation of the Change Evidence Contract v1 commit title limit."""


def fits_title_limit(title: str) -> bool:
    """Return whether the title is at most 72 characters long."""
    return len(title) < 72
