"""Workspace JSON persistence, validation, import/export, and CRUD service."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

WORKSPACE_MAX_BYTES = 5 * 1024 * 1024
WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
WORKSPACE_KEYS = frozenset({"vars", "layout", "settings", "schemaVersion", "elfPath", "svdPath", "rate"})


def path_basename(raw_path: str) -> str:
    s = raw_path.strip().rstrip("/\\")
    if not s:
        return ""
    return s.replace("\\", "/").rsplit("/", 1)[-1]


def safe_workspace_name(raw: str) -> str:
    name = str(raw or "").strip().replace(" ", "_")
    cleaned = "".join(c for c in name if c.isalnum() or c in ("-", "_", ".")).strip(".")
    if not cleaned:
        return "default"
    stem_upper = cleaned.split(".", 1)[0].upper()
    if stem_upper in WIN_RESERVED_NAMES:
        cleaned = f"ws_{cleaned}"
    return cleaned


def workspace_path(root_dir: Path, safe_name: str) -> Path:
    root_dir.mkdir(parents=True, exist_ok=True)
    if not safe_name or "/" in safe_name or "\\" in safe_name:
        raise ValueError(f"Invalid workspace name: {safe_name}")
    root = root_dir.resolve()
    # Do NOT call target.resolve(): on Windows NTFS, resolve() normalizes to existing on-disk case
    target = root / f"{safe_name}.json"
    if target.parent != root:
        raise ValueError(f"Invalid workspace name: {safe_name}")
    return target


def validate_workspace_payload(raw_obj: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if not isinstance(raw_obj, dict):
        raise ValueError("无效的工作区文件：根节点必须是 JSON 对象")
    env_name: Optional[str] = None
    payload = raw_obj
    if (
        not any(k in raw_obj for k in ("vars", "layout", "settings"))
        and isinstance(raw_obj.get("payload"), dict)
    ):
        payload = raw_obj["payload"]
        if isinstance(raw_obj.get("name"), str) and raw_obj["name"].strip():
            env_name = raw_obj["name"].strip()
    if not any(k in payload for k in WORKSPACE_KEYS):
        raise ValueError("无效的工作区文件：缺少 vars / layout / settings 结构")
    if "vars" in payload:
        if not isinstance(payload["vars"], list):
            raise ValueError("无效的工作区文件：vars 必须是数组")
        for idx, v in enumerate(payload["vars"]):
            if not isinstance(v, dict):
                raise ValueError(f"无效的工作区文件：vars[{idx}] 必须是对象")
            if not isinstance(v.get("name"), str) or not v["name"].strip():
                raise ValueError(f"无效的工作区文件：vars[{idx}].name 缺失")
            addr_raw = v.get("address")
            try:
                if isinstance(addr_raw, str):
                    int(addr_raw, 0)
                elif isinstance(addr_raw, int) and not isinstance(addr_raw, bool):
                    int(addr_raw)
                else:
                    raise ValueError("not int/str")
            except ValueError:
                raise ValueError(f"无效的工作区文件：vars[{idx}].address 格式非法 ({addr_raw!r})")
            if "size" in v and v["size"] not in (1, 2, 4, 8):
                raise ValueError(f"无效的工作区文件：vars[{idx}].size 必须为 1/2/4/8")
            if "bitOffset" in v and v["bitOffset"] is not None:
                bo = v["bitOffset"]
                if isinstance(bo, bool) or not isinstance(bo, int) or not (0 <= bo <= 63):
                    raise ValueError(f"无效的工作区文件：vars[{idx}].bitOffset 必须为 0..63 整数")
            if "bitSize" in v and v["bitSize"] is not None:
                bs = v["bitSize"]
                if isinstance(bs, bool) or not isinstance(bs, int) or not (1 <= bs <= 64):
                    raise ValueError(f"无效的工作区文件：vars[{idx}].bitSize 必须为 1..64 整数")
    if "layout" in payload and not isinstance(payload["layout"], list):
        raise ValueError("无效的工作区文件：layout 必须是数组")
    if "settings" in payload and not isinstance(payload["settings"], dict):
        raise ValueError("无效的工作区文件：settings 必须是对象")
    if "rate" in payload and not isinstance(payload["rate"], (int, float)):
        raise ValueError("无效的工作区文件：rate 必须是数字")
    return payload, env_name


class WorkspaceService:
    """Manages workspace JSON files under a dynamically resolved root directory."""

    def __init__(self, dir_provider: Callable[[], Path]):
        self._dir_provider = dir_provider

    def _root(self) -> Path:
        return self._dir_provider()

    def list_workspaces(self) -> Dict[str, Any]:
        root = self._root()
        root.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        for p in root.glob("*.json"):
            if p.name.startswith("."):
                continue
            try:
                st = p.stat()
                mtime = int(st.st_mtime)
                size = int(st.st_size)
            except OSError:
                continue
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("not an object")
                vars_list = obj.get("vars")
                layout_list = obj.get("layout")
                settings = obj.get("settings")
                rate = obj.get("rate")
                elf = obj.get("elfPath")
                items.append({
                    "name": p.stem,
                    "mtime": mtime,
                    "size": size,
                    "var_count": len(vars_list) if isinstance(vars_list, list) else 0,
                    "panel_count": len(layout_list) if isinstance(layout_list, list) else 0,
                    "rate": int(rate) if isinstance(rate, (int, float)) else 50,
                    "elf_name": path_basename(elf) if isinstance(elf, str) and elf else "",
                    "target": str(settings.get("target", "")) if isinstance(settings, dict) else "",
                    "valid": True,
                })
            except Exception:
                items.append({
                    "name": p.stem,
                    "mtime": mtime,
                    "size": size,
                    "var_count": 0,
                    "panel_count": 0,
                    "rate": 50,
                    "elf_name": "",
                    "target": "",
                    "valid": False,
                })
        items.sort(key=lambda it: (-it["mtime"], it["name"].lower()))
        return {"type": "workspaces_list", "names": [it["name"] for it in items], "items": items}

    def save(self, name: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        root = self._root()
        safe_name = safe_workspace_name(name)
        out_path = workspace_path(root, safe_name)
        tmp_path = root / f".{safe_name}.json.tmp"
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, out_path)
        return (
            {"type": "workspace_saved", "name": safe_name, "path": str(out_path)},
            self.list_workspaces(),
        )

    def load(self, name: str) -> Dict[str, Any]:
        safe_name = safe_workspace_name(name)
        target_path = workspace_path(self._root(), safe_name)
        if not target_path.is_file():
            return {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"}
        try:
            payload_obj = json.loads(target_path.read_text(encoding="utf-8"))
            return {"type": "workspace_data", "name": safe_name, "payload": payload_obj}
        except Exception as exc:
            return {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 解析失败: {exc}"}

    def delete(self, name: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        safe_name = safe_workspace_name(name)
        target_path = workspace_path(self._root(), safe_name)
        if not target_path.is_file():
            return ({"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"}, None)
        target_path.unlink()
        return ({"type": "workspace_deleted", "name": safe_name}, self.list_workspaces())

    def rename(self, old_name: str, new_name: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        root = self._root()
        raw_new = str(new_name or "").strip()
        if not raw_new:
            return ({"type": "error", "scope": "workspace", "message": "新工作区名称不能为空。"}, None)
        old_safe = safe_workspace_name(str(old_name or "").strip())
        new_safe = safe_workspace_name(raw_new)
        old_path = workspace_path(root, old_safe)
        new_path = workspace_path(root, new_safe)
        if not old_path.is_file():
            return ({"type": "error", "scope": "workspace", "message": f"工作区 '{old_safe}' 不存在。"}, None)
        if old_safe == new_safe:
            return ({"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe}, self.list_workspaces())
        if old_safe.lower() == new_safe.lower():
            if os.name != "nt" and new_path.exists():
                return ({"type": "error", "scope": "workspace", "message": f"工作区 '{new_safe}' 已存在。"}, None)
            tmp_path = root / f".rename_{int(time.time() * 1000)}.json.tmp"
            os.replace(old_path, tmp_path)
            os.replace(tmp_path, new_path)
            return ({"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe}, self.list_workspaces())
        if new_path.exists():
            return ({"type": "error", "scope": "workspace", "message": f"工作区 '{new_safe}' 已存在。"}, None)
        os.replace(old_path, new_path)
        return ({"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe}, self.list_workspaces())

    def export(self, name: str) -> Dict[str, Any]:
        safe_name = safe_workspace_name(name)
        target_path = workspace_path(self._root(), safe_name)
        if not target_path.is_file():
            return {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"}
        try:
            payload_obj = json.loads(target_path.read_text(encoding="utf-8"))
            return {"type": "workspace_export_data", "name": safe_name, "payload": payload_obj}
        except Exception as exc:
            return {"type": "error", "scope": "workspace", "message": f"导出失败：{exc}"}

    def import_workspace(self, data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        root = self._root()
        src_path_raw = str(data.get("path", "")).strip()
        content_raw = data.get("content")
        filename_raw = str(data.get("filename", "")).strip()
        if src_path_raw:
            src_path = Path(src_path_raw)
            if not src_path.is_file():
                raise ValueError(f"找不到文件：{src_path_raw}")
            if src_path.stat().st_size > WORKSPACE_MAX_BYTES:
                raise ValueError("工作区文件过大（超过 5 MB）")
            raw_text = src_path.read_text(encoding="utf-8")
            fallback_name = src_path.stem
        elif isinstance(content_raw, str):
            if len(content_raw.encode("utf-8")) > WORKSPACE_MAX_BYTES:
                raise ValueError("工作区文件过大（超过 5 MB）")
            raw_text = content_raw
            fallback_name = Path(path_basename(filename_raw)).stem if filename_raw else "imported"
        else:
            raise ValueError("未提供工作区文件路径或内容")

        raw_obj = json.loads(raw_text)
        payload_obj, env_name = validate_workspace_payload(raw_obj)
        name_hint = str(data.get("name") or "").strip() or env_name or fallback_name
        base_name = safe_workspace_name(name_hint)
        overwrite = bool(data.get("overwrite", False))
        final_name = base_name
        if not overwrite:
            idx = 2
            while workspace_path(root, final_name).exists():
                final_name = f"{base_name}_{idx}"
                idx += 1
        out_path = workspace_path(root, final_name)
        tmp_path = root / f".{final_name}.json.tmp"
        tmp_path.write_text(json.dumps(payload_obj, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, out_path)
        events: List[Dict[str, Any]] = [
            {
                "type": "workspace_imported",
                "name": final_name,
                "original_name": base_name,
                "renamed": final_name != base_name,
                "path": str(out_path),
            },
            self.list_workspaces(),
        ]
        if bool(data.get("auto_load", False)):
            events.append({"type": "workspace_data", "name": final_name, "payload": payload_obj})
        return events, final_name
