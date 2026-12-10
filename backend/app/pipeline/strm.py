"""STRM filename derivation and content template rendering.

Pure functions only: resolving the playback URL (``direct`` vs ``resolver``
strategy, token signing) belongs to the planner/executor tasks; here the
URL arrives already resolved.

The STRM filename follows the video naming template with the extension
replaced by ``.strm`` — one STRM per movie / episode. The default content
is a single line holding the playback URL plus a trailing newline.
"""

from pathlib import PurePosixPath

DEFAULT_STRM_TEMPLATE = "{{ playback_url }}\n"
_PLAYBACK_URL_PLACEHOLDER = "{{ playback_url }}"


def strm_filename(video_target_path: str) -> str:
    """Derive the STRM path from the video target path (extension → ``.strm``)."""
    path = PurePosixPath(video_target_path)
    if not path.suffix:
        raise ValueError(f"video target path has no extension: {video_target_path}")
    return str(path.with_suffix(".strm"))


def render_strm_content(playback_url: str, template: str | None = None) -> str:
    """Render STRM file content by substituting the ``{{ playback_url }}`` placeholder."""
    return (template if template is not None else DEFAULT_STRM_TEMPLATE).replace(
        _PLAYBACK_URL_PLACEHOLDER, playback_url
    )
