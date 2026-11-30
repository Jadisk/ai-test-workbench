# -*- coding: utf-8 -*-
"""轻量读取流水线标准版；仅依赖标准库，不导入 src（兼容 frozen）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


class StandardError(ValueError):
    """标准版清单、页面或资产缺失/非法。"""


def _released_at(value: object, page_id: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise StandardError(f"标准版页面缺少 released_at：{page_id}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except ValueError as exc:
        raise StandardError(f"标准版页面 released_at 非法：{page_id}") from exc


def load_standard_page(
    page: str | None = None, *, root: Path | None = None,
    required: tuple[str, ...] = ("test_points", "test_cases"),
) -> dict:
    """返回最新（或指定）页面的 id/name 与要求阶段的标准资产绝对路径。"""
    root = (root or Path(__file__).resolve().parent.parent).resolve()
    registry = root / "pipeline" / "standard.json"
    if not registry.is_file():
        raise StandardError(f"标准版清单不存在：{registry}")
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StandardError(f"无法读取标准版清单 {registry}：{exc}") from exc
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        raise StandardError(f"标准版清单 pages 必须是对象：{registry}")
    if not pages:
        raise StandardError(f"尚未发布任何标准版页面：{registry}")

    selected = page.strip() if isinstance(page, str) else ""
    if selected:
        if selected in pages:
            page_id = selected
        else:
            matches = [key for key, record in pages.items() if isinstance(record, dict) and record.get("name") == selected]
            if len(matches) != 1:
                raise StandardError(f"标准版页面不存在或名称不唯一：{selected}")
            page_id = matches[0]
    else:
        eligible = [
            key for key, value in pages.items()
            if isinstance(value, dict) and all(isinstance(value.get(stage), dict) for stage in required)
        ]
        if not eligible:
            raise StandardError(f"尚未存在包含 {'/'.join(required)} 的标准版页面")
        page_id = max(
            eligible,
            key=lambda key: (_released_at(pages[key].get("released_at"), key), key),
        )

    record = pages[page_id]
    if not isinstance(record, dict) or not isinstance(record.get("name"), str) or not record["name"].strip():
        raise StandardError(f"标准版页面缺少名称：{page_id}")
    _released_at(record.get("released_at"), page_id)
    result = {"page": page_id, "name": record["name"]}
    for key in required:
        if key not in {"test_points", "test_cases"}:
            raise StandardError(f"未知标准版阶段：{key}")
        asset = record.get(key)
        relative = asset.get("path") if isinstance(asset, dict) else None
        if not isinstance(relative, str) or not relative.strip():
            raise StandardError(f"标准版页面缺少 {key}.path：{page_id}")
        path = Path(relative)
        path = path if path.is_absolute() else root / path
        path = path.resolve()
        if not path.is_relative_to(root):
            raise StandardError(f"标准版资产路径不在项目内：{relative}")
        if not path.is_file():
            raise StandardError(f"标准版资产不存在：{path}")
        result[key] = str(path)
    return result


def retired_case_ids(root: Path | None = None) -> set[str]:
    """汇总所有标准版页面退役的用例编号，避免工作台再次生成旧脚本。"""
    root = (root or Path(__file__).resolve().parent.parent).resolve()
    registry = root / "pipeline" / "standard.json"
    if not registry.is_file():
        raise StandardError(f"标准版清单不存在：{registry}")
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StandardError(f"无法读取标准版清单 {registry}：{exc}") from exc
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        raise StandardError(f"标准版清单 pages 必须是对象：{registry}")
    ids: set[str] = set()
    for page_id, page in pages.items():
        retired = page.get("retired") if isinstance(page, dict) else None
        records = retired.get("test_cases") if isinstance(retired, dict) else None
        if not isinstance(records, list):
            continue
        for record in records:
            value = record.get("id") if isinstance(record, dict) else record
            if isinstance(value, str) and value.strip():
                ids.add(value.strip())
    return ids
