"""Qualified Python callable inventory for coverage and complexity."""
import ast


def definitions(node, prefix=''):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            yield from definitions(child, prefix + child.name + '.')
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            name = getattr(child, 'name', f'<lambda>@{child.lineno}:{child.col_offset}')
            yield prefix + name, child
            yield from definitions(child, prefix + name + '.')
        else:
            yield from definitions(child, prefix)
