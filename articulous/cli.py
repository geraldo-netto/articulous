"""
Command-line parsing, CLI option container, and the top-level entry
point that wires every other module together.
"""
import argparse
import logging
import sys
from pathlib import Path

from .config import LOG_LEVELS, apply_cli_overrides, load_or_create_config, normalize_configuration
from .engines import check_dependencies
from .filesystem import regular_file_opener
from .pipeline import _run_normalized_build
from .sections import SECTION_HELP, SECTION_NAMES
from .configuration_contracts import BuildRequest


_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"


def parse_cli_args(argv=None):
    """Parse command-line arguments for the static site generator."""
    parser = argparse.ArgumentParser(
        description="Static Site Generator — XML + XSLT pipeline"
    )
    parser.add_argument(
        "--config", type=str, default="config.json",
        help="Path to configuration file",
    )
    parser.add_argument(
        "--only", type=str, default=None,
        help=f"Comma-separated list of sections to build ({SECTION_HELP}). Blank or comma-only values select all sections.",
    )
    parser.add_argument(
        "--lang", action="append",
        help="Limit article/listing languages; global feeds stay complete (can repeat)",
    )
    parser.add_argument(
        "--slug", action="append",
        help="Limit article slugs; shared listings/feeds stay complete (can repeat)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Plan without publishing outputs or saving the build cache",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Rebuild selected outputs and assets, ignoring fingerprints",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="Enable verbose logging",
    )
    return parser.parse_args(argv)


class CliOptions:
    """
    Wrapper around parsed CLI arguments.
    Normalizes lists and comma-separated values.
    """

    def __init__(self, args):
        self.config_path = Path(args.config)
        self.only_sections = _parse_only_sections(args.only)
        self.only_langs = args.lang if args.lang else None
        self.only_slugs = args.slug if args.slug else None
        self.dry_run = args.dry_run
        self.force_full_build = args.force
        self.verbose = args.verbose

    def as_request(self) -> BuildRequest:
        return BuildRequest(
            config_path=self.config_path, only_sections=self.only_sections,
            only_langs=self.only_langs, only_slugs=self.only_slugs, dry_run=self.dry_run,
            force_full_build=self.force_full_build, verbose=self.verbose,
        )


def _parse_only_sections(raw):
    """
    Split a comma-separated ``--only`` value and validate every name
    against the known section set. Unknown names previously fell through
    silently (the dispatcher just skipped them), turning a typo into a
    no-op build with no diagnostic.
    """
    if raw is None:
        return None
    sections = [s.strip() for s in raw.split(",") if s.strip()]
    if not sections:
        logging.getLogger(__name__).warning("Empty --only selection builds all sections and may prune stale outputs")
        return None
    invalid = [s for s in sections if s not in SECTION_NAMES]
    if invalid:
        raise ValueError(
            f"Unknown section(s) in --only: {invalid}. "
            f"Valid sections: {sorted(SECTION_NAMES)}"
        )
    return sections


def _resolve_log_level(level_name: str) -> int:
    name = (level_name or "INFO").upper()
    if name not in LOG_LEVELS:
        name = "INFO"
    return getattr(logging, name)


def _resolve_log_file(project_root: Path, log_file: str) -> Path:
    root = project_root.resolve()
    resolved = (project_root / log_file).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(
            f"logging.file={log_file!r} resolves outside project root: "
            f"{resolved} (project_root={root})"
        )
    return resolved


class _ConsoleLogHandler(logging.StreamHandler):
    def __init__(self):
        super().__init__(sys.stdout)


class _AppendLogHandler(logging.FileHandler):
    def _open(self):
        return open(
            self.baseFilename, "a", encoding=self.encoding,
            errors=self.errors, opener=regular_file_opener,
        )


def setup_logging(config, project_root: Path, verbose: bool = False):
    """Replace only handlers installed by the CLI after opening the new log."""
    level = (
        logging.DEBUG if verbose
        else _resolve_log_level(config["logging"]["level"])
    )
    log_file = config["logging"].get("file")
    file_path = _resolve_log_file(project_root, log_file) if log_file else None

    formatter = logging.Formatter(_LOG_FORMAT)
    handlers: list[logging.Handler] = [_ConsoleLogHandler()]
    if file_path is not None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        destination = _AppendLogHandler(file_path, encoding="utf-8")
        destination.setLevel(level)
        handlers.append(destination)

    root = logging.getLogger()
    for handler in root.handlers[:]:
        if isinstance(handler, (_ConsoleLogHandler, _AppendLogHandler)):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)

    logging.debug("Logging initialized")


def main(argv=None) -> None:
    """Top-level entrypoint used by the console script and python -m articulous."""
    args = parse_cli_args(argv)
    cli = CliOptions(args).as_request()
    project_root = Path.cwd()

    if not cli.config_path.exists():
        normalize_configuration({}, cli, project_root)
    config = load_or_create_config(cli.config_path)
    apply_cli_overrides(config, cli, project_root)
    setup_logging(config, project_root, verbose=cli.verbose)
    check_dependencies(config, project_root)
    logging.info("Starting build...")
    _run_normalized_build(cli, config, project_root)
