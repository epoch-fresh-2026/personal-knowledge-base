"""ORM 模型统一注册表（Phase 5 底座解耦）。

- shared 层不直接 import 任何 modules.*.domain.models，避免底座反向依赖业务；
- 领域模型在定义完成后通过 register_model 主动登记（控制反转）；
- get_model 在尚未显式登记时，从 SQLAlchemy Base.registry.mappers 按类名解析，
  兼容仅通过 Base.metadata 注册模型的既有测试与启动路径；
- 重复登记必须是同一个 ORM 类对象，防止出现第二套表映射。
"""

from __future__ import annotations

from typing import Any

_MODELS: dict[str, Any] = {}


class ModelNotRegisteredError(RuntimeError):
    """请求的 ORM 模型尚未在 Base 元数据或注册表中登记。"""


def register_model(name: str, model: Any) -> None:
    """登记领域模型；重复登记同一类对象为幂等操作。"""
    if not isinstance(name, str) or not name:
        raise ValueError("模型名称必须为非空字符串")
    if getattr(model, "__name__", None) != name:
        raise ValueError(f"模型名称与类名不一致：{name} != {getattr(model, '__name__', None)}")

    existing = _MODELS.get(name)
    if existing is not None and existing is not model:
        raise ValueError(f"ORM 模型重复注册且不是同一个类对象：{name}")
    _MODELS[name] = model


def get_model(name: str) -> Any:
    """按名称解析 ORM 模型类；不导入任何业务模块。"""
    model = _MODELS.get(name)
    if model is not None:
        return model

    from shared.db import Base  # 延迟导入，避免 shared.db <-> registry 模块级循环

    for mapper in Base.registry.mappers:
        if mapper.class_.__name__ == name:
            _MODELS[name] = mapper.class_
            return mapper.class_

    raise ModelNotRegisteredError(
        f"ORM 模型尚未注册：{name}（请先导入对应领域模型模块）"
    )


def registered_model_names() -> tuple[str, ...]:
    """返回当前已显式登记的模型名称快照，供守卫测试使用。"""
    return tuple(sorted(_MODELS))
