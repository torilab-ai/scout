"""Keep MCP replies small: every reply stays in the host model's context for the rest of its conversation.

- Saved paths (a case's `execution`, a setup block's `actions`) are returned without the fields that only repeat the
  contract's defaults. Sending one back unchanged gives the same execution, since validation fills the defaults in.
- Screenshots are sent at a reading size (long edge REVIEW_LONG_EDGE) unless the host asks for full size: a phone
  screen at 1080x2340 costs about 1,500 image tokens, at half that about 850, and its text stays legible.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import types
import typing
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .execution_contract import Action, Execution

REVIEW_LONG_EDGE = 1200
_KEEP = {'schema_version'}  # Says which contract the rest is read against.
_ACTION_REQUIRED = {name for name, field in Action.model_fields.items() if field.is_required()}


def _submodel(annotation: Any) -> type[BaseModel] | None:
    """The model a field holds, directly, as Optional, or as list items."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):return annotation
    if typing.get_origin(annotation) in (typing.Union, types.UnionType, list):
        for arg in typing.get_args(annotation):
            found = _submodel(arg)
            if found is not None:return found
    return None


def _default(field: Any, model: type[BaseModel] | None) -> Any:
    value = field.get_default(call_default_factory=True)
    if isinstance(value, BaseModel):return compact_model(value.model_dump(mode='json'), type(value))
    return value


def compact_model(data: dict[str, Any], model: type[BaseModel]) -> dict[str, Any]:
    """Drop the keys whose value is the model's default, recursively. Unknown keys are kept as they are."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        field = model.model_fields.get(key)
        if field is None or key in _KEEP:
            out[key] = value
            continue
        sub = _submodel(field.annotation)
        if sub is not None and isinstance(value, dict):value = compact_model(value, sub)
        elif sub is not None and isinstance(value, list):value = [compact_model(item, sub) if isinstance(item, dict) else item for item in value]
        if not field.is_required() and value == _default(field, sub):continue
        out[key] = value
    return out


def _is_action_list(value: Any) -> bool:
    return bool(value) and isinstance(value, list) and all(isinstance(item, dict) and _ACTION_REQUIRED <= item.keys() for item in value)


def compact_reply(value: Any) -> Any:
    """A reply with every saved path in it compacted; everything else is unchanged."""
    if isinstance(value, list):return [compact_reply(item) for item in value]
    if not isinstance(value, dict):return value
    out = {}
    for key, item in value.items():
        if key in ('execution', 'source_execution') and isinstance(item, dict) and isinstance(item.get('actions'), list):
            item = compact_model(compact_reply(item), Execution)
        elif key == 'actions' and _is_action_list(item):
            item = [compact_model(action, Action) for action in item]
        else:
            item = compact_reply(item)
        out[key] = item
    return out


def review_image(data: bytes, full_size: bool = False) -> tuple[bytes, str]:
    """The image to send the host, with its format. Scaled down to REVIEW_LONG_EDGE as JPEG unless full_size; when no
    scaler is available (sips on macOS, or Pillow) the original PNG is sent."""
    if full_size:return data, 'png'
    try:
        from PIL import Image as PILImage  # type: ignore[import-not-found]
        import io
        image = PILImage.open(io.BytesIO(data))
        if max(image.size) <= REVIEW_LONG_EDGE:return data, 'png'
        image.thumbnail((REVIEW_LONG_EDGE, REVIEW_LONG_EDGE))
        buffer = io.BytesIO()
        image.convert('RGB').save(buffer, 'JPEG', quality=80)
        return buffer.getvalue(), 'jpeg'
    except ImportError:pass
    except Exception:return data, 'png'
    sips = shutil.which('sips')
    if not sips:return data, 'png'
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / 'in.png', Path(folder) / 'out.jpg'
        source.write_bytes(data)
        try:
            size = subprocess.run([sips, '-g', 'pixelWidth', '-g', 'pixelHeight', str(source)], capture_output=True, text=True, timeout=10).stdout
            if max(int(line.split()[-1]) for line in size.splitlines() if 'pixel' in line) <= REVIEW_LONG_EDGE:return data, 'png'
            subprocess.run([sips, '-s', 'format', 'jpeg', '-s', 'formatOptions', '80', '-Z', str(REVIEW_LONG_EDGE), str(source), '--out', str(target)],
                           capture_output=True, timeout=20, check=True)
            return target.read_bytes(), 'jpeg'
        except (OSError, ValueError, subprocess.SubprocessError):
            return data, 'png'
