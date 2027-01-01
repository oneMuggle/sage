# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料自动生成（soft_copyright）。

从程序代码确定性生成软件著作权登记所需的材料：

- 源程序文档：前 30 页 + 后 30 页（50 行/页、连续行号、页眉页码域）；
- 用户说明书草稿：事实驱动五章 + 自定义 blocks 覆盖。

REST: ``/api/v1/soft-copyright/*``；Agent 工具：``software_copyright_scan`` /
``software_copyright_generate``。
"""
from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
