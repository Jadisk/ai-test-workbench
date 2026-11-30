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


def _registry(root: Path | None = None) -> tuple[Path, dict]:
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
    return root, data


def standard_choices(stage: str, *, root: Path | None = None) -> list[tuple[str, str]]:
    """列出清单登记的标准资产，标签带页面与版本。"""
    if stage not in {"test_points", "test_cases"}:
        raise StandardError(f"未知标准版阶段：{stage}")
    project_root, data = _registry(root)
    choices = []
    seen = set()
    for page_id, record in data["pages"].items():
        asset = record.get(stage) if isinstance(record, dict) else None
        relative = asset.get("path") if isinstance(asset, dict) else None
        if not isinstance(relative, str) or not relative.strip():
            continue
        path = Path(relative)
        path = (path if path.is_absolute() else project_root / path).resolve()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        label = f"{page_id} · {asset.get('version', '')} · {path.name}"
        choices.append((label, str(path)))
    return choices


def load_standard_asset(path: str | Path, stage: str, *, root: Path | None = None) -> dict:
    """只接受标准清单中登记的资产，并再次限制在对应标准目录。"""
    if stage not in {"test_points", "test_cases"}:
        raise StandardError(f"未知标准版阶段：{stage}")
    project_root, data = _registry(root)
    directory = (project_root / "pipeline" / ("02-test-points" if stage == "test_points" else "03-test-cases")).resolve()
    selected = Path(path).resolve()
    if not selected.is_relative_to(directory):
        raise StandardError(f"所选文件不在标准版目录内：{path}")
    if not selected.is_file():
        raise StandardError(f"所选标准版文件不存在：{selected}")
    for page_id, record in data["pages"].items():
        asset = record.get(stage) if isinstance(record, dict) else None
        relative = asset.get("path") if isinstance(asset, dict) else None
        if not isinstance(relative, str):
            continue
        candidate = Path(relative)
        candidate = (candidate if candidate.is_absolute() else project_root / candidate).resolve()
        if candidate == selected:
            if not isinstance(record, dict) or not isinstance(record.get("name"), str) or not record["name"].strip():
                raise StandardError(f"标准版页面缺少名称：{page_id}")
            _released_at(record.get("released_at"), page_id)
            return {"page": page_id, "name": record["name"], stage: str(selected)}
    raise StandardError(f"所选文件未登记为标准版资产：{selected}")


def load_standard_page_for_screenshot(path: str | Path, *, root: Path | None = None) -> dict:
    """按来源截图定位页面，并读取其标准测试点。"""
    project_root, data = _registry(root)
    selected = Path(path).resolve()
    if not selected.is_relative_to((project_root / "pipeline" / "01-screenshots").resolve()):
        raise StandardError(f"所选截图不在标准版目录内：{path}")
    if not selected.is_file():
        raise StandardError(f"所选截图不存在：{selected}")
    for page_id, record in data["pages"].items():
        sources = record.get("sources") if isinstance(record, dict) else None
        if not isinstance(sources, list):
            continue
        for source in sources:
            relative = source.get("path") if isinstance(source, dict) else None
            if not isinstance(relative, str):
                continue
            candidate = Path(relative)
            candidate = (candidate if candidate.is_absolute() else project_root / candidate).resolve()
            if candidate == selected:
                return load_standard_page(page_id, root=project_root, required=("test_points",))
    raise StandardError(f"所选截图未关联已发布页面：{selected}")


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
