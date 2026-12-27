"""Runtime ESM user-plugin directory management service."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import quote

from backend.workspace_service import WIN_RESERVED_NAMES, path_basename

PLUGIN_MAX_BYTES = 2 * 1024 * 1024


def safe_plugin_filename(raw: str) -> str:
    base = path_basename(str(raw or ""))
    if not base or base.startswith("."):
        raise ValueError("插件文件名无效")
    lower = base.lower()
    if lower.endswith(".mjs"):
        ext = ".mjs"
        stem_raw = base[:-4]
    elif lower.endswith(".js"):
        ext = ".js"
        stem_raw = base[:-3]
    else:
        raise ValueError("仅支持 .js 或 .mjs 插件文件")
    stem = "".join(c for c in stem_raw.replace(" ", "_") if c.isalnum() or c in ("-", "_")).strip("._-")
    if not stem:
        raise ValueError("插件文件名无效")
    if stem.upper() in WIN_RESERVED_NAMES:
        stem = f"plugin_{stem}"
    return f"{stem}{ext}"


def plugin_path(root_dir: Path, filename: str) -> Path:
    root_dir.mkdir(parents=True, exist_ok=True)
    if not filename or "/" in filename or "\\" in filename or filename.startswith("."):
        raise ValueError(f"Invalid plugin filename: {filename}")
    root = root_dir.resolve()
    target = root / filename
    if target.parent != root:
        raise ValueError(f"Invalid plugin filename: {filename}")
    return target


class PluginService:
    """Manages zero-compile `.js`/`.mjs` runtime plugins under a dynamic directory."""

    def __init__(self, dir_provider: Callable[[], Path]):
        self._dir_provider = dir_provider

    def _root(self) -> Path:
        return self._dir_provider()

    def list_plugins(self) -> Dict[str, Any]:
        root = self._root()
        root.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() not in (".js", ".mjs"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            items.append({
                "filename": p.name,
                "url": f"/user-plugins/{quote(p.name)}?v={st.st_mtime_ns}",
                "mtime": int(st.st_mtime),
                "size": int(st.st_size),
            })
        return {"type": "plugins_list", "dir": str(root), "items": items}

    def import_plugin(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        root = self._root()
        src_path_raw = str(data.get("path", "")).strip()
        content_raw = data.get("content")
        filename_raw = str(data.get("filename", "")).strip()
        if src_path_raw:
            src_path = Path(src_path_raw)
            if not src_path.is_file():
                raise ValueError(f"找不到文件：{src_path_raw}")
            if src_path.stat().st_size > PLUGIN_MAX_BYTES:
                raise ValueError("插件文件过大（超过 2 MB）")
            safe_name = safe_plugin_filename(filename_raw or src_path.name)
            raw_text = src_path.read_text(encoding="utf-8")
        elif isinstance(content_raw, str):
            if len(content_raw.encode("utf-8")) > PLUGIN_MAX_BYTES:
                raise ValueError("插件文件过大（超过 2 MB）")
            safe_name = safe_plugin_filename(filename_raw)
            raw_text = content_raw
        else:
            raise ValueError("未提供插件文件路径或内容")
        if not raw_text.strip():
            raise ValueError("插件文件内容为空")
        out_path = plugin_path(root, safe_name)
        tmp_path = root / f".{safe_name}.tmp"
        tmp_path.write_text(raw_text, encoding="utf-8", newline="\n")
        os.replace(tmp_path, out_path)
        return [
            {"type": "plugin_imported", "filename": safe_name, "path": str(out_path)},
            self.list_plugins(),
        ]

    def delete_plugin(self, filename: str) -> List[Dict[str, Any]]:
        raw_name = str(filename or "").strip()
        if (
            not raw_name
            or "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or raw_name.startswith(".")
            or not raw_name.lower().endswith((".js", ".mjs"))
        ):
            raise ValueError("插件文件名无效")
        target_path = plugin_path(self._root(), raw_name)
        if not target_path.is_file():
            return [{"type": "error", "scope": "plugin", "message": f"插件 '{raw_name}' 不存在。"}]
        target_path.unlink()
        return [
            {"type": "plugin_deleted", "filename": raw_name},
            self.list_plugins(),
        ]

    def open_plugins_dir(self) -> str:
        root = self._root()
        root.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(root))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(root)])
        else:
            subprocess.Popen(["xdg-open", str(root)])
        return str(root)
