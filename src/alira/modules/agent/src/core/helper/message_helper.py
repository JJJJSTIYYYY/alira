"""Text projections used for conversation sizing and compression."""

import base64
import json
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image

from alira.modules.agent.src.shared.model.message import (
    AliraMessage,
    ReasoningContent,
    TextContent,
    ToolCall,
    ImageContent
)


def load_image(path: Path | str, normalize_to_px: int = 512) -> str:
    """Return a local image as an ASCII Base64 string, without a data URL prefix.

    Args:
        path: Image file to read, at most 15 MiB (15 * 1024 * 1024 bytes).
            Equivalent resolved paths share cached results.
        normalize_to_px: Positive size threshold. If either dimension exceeds
            it, reduce the longest edge to normalize_to_px pixels, preserving
            aspect ratio. Images at or below this threshold are never enlarged.

    Resized images are encoded as PNG; otherwise the original bytes are used.
    Up to 128 results are cached by resolved path, modification time, file size
    and threshold, avoiding repeated reads, resizing and Base64 encoding.
    File changes invalidate reuse on the next call. Animated images use their
    first frame when resized. File and Pillow decoding errors propagate.

    Raises:
        ValueError: If normalize_to_px is not positive.
        OverflowError: If the file exceeds 15 MiB.
    """
    if normalize_to_px <= 0:
        raise ValueError("normalize_to_px must be positive")
    resolved = Path(path).resolve()
    stat = resolved.stat()
    if stat.st_size > 15 * 1024 * 1024:
        raise OverflowError("Image file must not exceed 15 MiB")
    return _load_image_cached(resolved, stat.st_mtime_ns, stat.st_size, normalize_to_px)


@lru_cache(maxsize=128)
def _load_image_cached(
    path: Path, modified_ns: int, size: int, normalize_to_px: int,
) -> str:
    """Cache immutable output; file metadata participates in the cache key."""
    data = path.read_bytes()
    with Image.open(BytesIO(data)) as image:
        if max(image.size) > normalize_to_px:
            image.thumbnail((normalize_to_px, normalize_to_px), Image.Resampling.LANCZOS)
            with BytesIO() as output:
                image.save(output, format="PNG")
                data = output.getvalue()
    return base64.b64encode(data).decode("ascii")


def get_message_text(message: AliraMessage, include_images: bool = True, ) -> str:
    """Render text, visible reasoning and tool calls, optional omitting multimodal data.

    Reasoning and tool calls use readable tags. Opaque reasoning feedback is
    omitted. Message role/name and application fields are outside this projection.
    The message and its content are not modified.
    """
    parts: list[str] = []
    for part in message.content:
        if isinstance(part, TextContent):
            parts.append(part.text)
        elif isinstance(part, ReasoningContent):
            if part.reasoning:
                parts.append(f"<reasoning>\n{part.reasoning}\n</reasoning>")
        elif isinstance(part, ImageContent):
            if part.source and include_images:
                parts.append
        elif isinstance(part, ToolCall):
            arguments = json.dumps(part.arguments, ensure_ascii=False)
            parts.append(
                f'<tool_call name="{part.name}" id="{part.call_id}">\n'
                f"{arguments}\n</tool_call>"
            )
    return "\n".join(parts)


def compute_messages_length(messages: list[AliraMessage], include_images: bool = True) -> list[int]:
    """Return each message's rendered text length, in the original order.

    Lengths count Unicode characters, including the projection's reasoning/tool
    tags and separators. Images and opaque feedback contribute no characters.
    Empty or image-only messages have length zero; an empty input returns [].
    """
    return [len(get_message_text(message, include_images)) for message in messages]
