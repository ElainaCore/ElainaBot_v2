"""Python 源码静态读取工具。"""

import ast
import os

PLUGIN_ENTRIES = ('index.py', 'app.py', 'main.py')


def find_plugin_entry(directory, sources=None):
    """用同一优先级选择包式插件入口，可复用监视器已经读取的快照。"""
    exists = os.path.isfile if sources is None else sources.__contains__
    for name in PLUGIN_ENTRIES:
        path = os.path.join(directory, name)
        if exists(path):
            return path
    return None


def read_dict_assignment(file_path: str, variable_name: str) -> dict | None:
    """静态读取模块顶层字典赋值，不执行目标源码。"""
    if not os.path.isfile(file_path):
        return None
    try:
        with open(file_path, encoding='utf-8') as f:
            tree = ast.parse(f.read())
        for node in ast.iter_child_nodes(tree):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == variable_name
            ):
                value = ast.literal_eval(node.value)
                return value if isinstance(value, dict) else None
    except (OSError, SyntaxError, TypeError, ValueError):
        pass
    return None
