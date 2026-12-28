"""Validate generated output paths before recording or preparing them."""
import os
from pathlib import Path
from typing import NamedTuple, Protocol

from .filesystem import validate_output_path, validate_path_length
from .migrations import OutputMigrations


class OutputContext(Protocol):
    @property
    def output_dir(self) -> Path:
        ...

    @property
    def output_migrations(self) -> OutputMigrations | None:
        ...


class AdmittedOutput(NamedTuple):
    path: Path
    relative: str


def admit_output(ctx: OutputContext, output_path: Path) -> AdmittedOutput:
    """Admit a path already joined to ``ctx.output_dir``, absolute or cwd-relative."""
    root = ctx.output_migrations.root if ctx.output_migrations is not None else ctx.output_dir.resolve()
    candidate = Path(os.path.abspath(output_path))
    if not candidate.is_relative_to(root):
        raise ValueError(
            f"Generated output path escapes output_dir: {output_path} "
            f"(output_dir={ctx.output_dir})"
        )
    limits = ctx.output_migrations.path_limits if ctx.output_migrations is not None else None
    validate_path_length(candidate, limits=limits)
    if ctx.output_migrations is None:
        validate_output_path(candidate)
    else:
        ctx.output_migrations.admit_path(candidate)
    return AdmittedOutput(candidate, candidate.relative_to(root).as_posix())
