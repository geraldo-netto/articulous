"""Unit tests for articulous.cli."""
import logging
from typing import cast

import pytest

from articulous.cli import (
    _AppendLogHandler,
    _ConsoleLogHandler,
    build_request,
    _resolve_log_level,
    main,
    parse_cli_args,
    setup_logging,
)


# --- parse_cli_args + build_request ---

def test_parse_cli_args_defaults():
    args = parse_cli_args([])
    assert args.config == "config.json"
    assert args.only is None
    assert args.lang is None
    assert args.slug is None


def test_cli_options_defaults(caplog):
    cli = build_request(parse_cli_args([]))
    assert cli.only_sections is None
    assert cli.only_langs is None
    assert cli.only_slugs is None
    assert cli.dry_run is False
    assert cli.force_full_build is False
    assert cli.verbose is False
    assert "Empty --only" not in caplog.text


def test_cli_options_only_splits():
    cli = build_request(parse_cli_args(["--only", "articles, rss, , tags"]))
    assert cli.only_sections == ("articles", "rss", "tags")


def test_cli_options_only_empty_string_means_none(caplog):
    cli = build_request(parse_cli_args(["--only", ""]))
    assert cli.only_sections is None
    assert "may prune stale outputs" not in caplog.text


def test_cli_options_only_whitespace_only_means_none(caplog):
    cli = build_request(parse_cli_args(["--only", " , , "]))
    assert cli.only_sections is None
    assert "may prune stale outputs" not in caplog.text


def test_cli_options_only_rejects_unknown_section():
    args = parse_cli_args(["--only", "articles,rrs"])
    with pytest.raises(ValueError, match="Unknown section"):
        build_request(args)


def test_cli_options_appendable_flags():
    cli = build_request(parse_cli_args(
        ["--lang", "en", "--lang", "fr", "--slug", "a", "--slug", "b"],
    ))
    assert cli.only_langs == ("en", "fr")
    assert cli.only_slugs == ("a", "b")


def test_cli_options_force_dry_verbose():
    cli = build_request(parse_cli_args(["--force", "--dry-run", "-v"]))
    assert cli.force_full_build is True
    assert cli.dry_run is True
    assert cli.verbose is True


# --- _resolve_log_level ---

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("DEBUG", logging.DEBUG),
        ("info", logging.INFO),
        ("warning", logging.WARNING),
        ("ERROR", logging.ERROR),
        ("CRITICAL", logging.CRITICAL),
    ],
)
def test_resolve_log_level_valid(raw, expected):
    assert _resolve_log_level(raw) == expected


def test_resolve_log_level_invalid_falls_back():
    assert _resolve_log_level("BOGUS") == logging.INFO


def test_resolve_log_level_none_falls_back():
    assert _resolve_log_level(cast(str, None)) == logging.INFO


# --- setup_logging ---

def test_setup_logging_idempotent(tmp_path):
    cfg = {"logging": {"level": "INFO", "file": None}}
    setup_logging(cfg, tmp_path)
    n1 = sum(isinstance(h, _ConsoleLogHandler) for h in logging.getLogger().handlers)
    setup_logging(cfg, tmp_path)
    n2 = sum(isinstance(h, _ConsoleLogHandler) for h in logging.getLogger().handlers)
    assert n1 == n2 == 1


def test_setup_logging_verbose_overrides(tmp_path):
    cfg = {"logging": {"level": "WARNING", "file": None}}
    setup_logging(cfg, tmp_path, verbose=True)
    assert logging.getLogger().level == logging.DEBUG


@pytest.mark.parametrize("next_file", ["app.log", None])
def test_setup_logging_closes_previous_file_handler(tmp_path, next_file):
    cfg = {"logging": {"level": "INFO", "file": "app.log"}}
    setup_logging(cfg, tmp_path)
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, _AppendLogHandler))
    previous_stream = handler.stream
    assert previous_stream is not None
    assert not previous_stream.closed
    cfg["logging"]["file"] = next_file
    setup_logging(cfg, tmp_path)
    assert handler not in logging.getLogger().handlers
    assert handler.stream is None
    assert previous_stream.closed
    setup_logging({"logging": {"level": "INFO", "file": None}}, tmp_path)


def test_setup_logging_adds_file_handler(tmp_path):
    log_file = tmp_path / "app.log"
    cfg = {"logging": {"level": "INFO", "file": log_file.name}}
    setup_logging(cfg, tmp_path)
    handlers = logging.getLogger().handlers
    assert any(isinstance(h, _AppendLogHandler) for h in handlers)
    # close file handlers so tmp_path can be cleaned
    for h in handlers.copy():
        if isinstance(h, _AppendLogHandler):
            h.close()
            logging.getLogger().removeHandler(h)


def test_setup_logging_rejects_traversing_log_file(tmp_path):
    cfg = {"logging": {"level": "INFO", "file": "../app.log"}}
    with pytest.raises(ValueError, match="outside project root"):
        setup_logging(cfg, tmp_path)


def test_setup_logging_creates_nested_log_directory(tmp_path):
    cfg = {"logging": {"level": "INFO", "file": "logs/build/run.log"}}
    setup_logging(cfg, tmp_path)
    logging.info("nested log message")
    assert "nested log message" in (tmp_path / "logs/build/run.log").read_text()
    for handler in logging.getLogger().handlers.copy():
        if isinstance(handler, _AppendLogHandler):
            logging.getLogger().removeHandler(handler)
            handler.close()


def test_setup_logging_rejects_absolute_log_file_outside_root(tmp_path):
    outside = tmp_path.parent / "articulous-outside.log"
    cfg = {"logging": {"level": "INFO", "file": str(outside)}}
    with pytest.raises(ValueError, match="outside project root"):
        setup_logging(cfg, tmp_path)


def test_setup_logging_accepts_absolute_log_file_inside_root(tmp_path):
    log_file = tmp_path / "inside.log"
    cfg = {"logging": {"level": "INFO", "file": str(log_file)}}
    setup_logging(cfg, tmp_path)
    handlers = logging.getLogger().handlers
    assert any(isinstance(h, _AppendLogHandler) for h in handlers)
    for h in handlers.copy():
        if isinstance(h, _AppendLogHandler):
            h.close()
            logging.getLogger().removeHandler(h)


# --- main ---

def test_main_invokes_run_build(monkeypatch, site_root):
    called = {}

    def fake_run_build(cli, cfg, project_root):
        called["cli"] = cli
        called["root"] = project_root

    monkeypatch.setattr("articulous.cli._run_normalized_build", fake_run_build)
    # site_root fixture has already chdir'd into the fixture site, so
    # Path.cwd() naturally returns it.
    main(["--force"])
    assert called["cli"].force_full_build is True
    assert called["root"] == site_root.resolve()


def test_main_admits_existing_configuration_once(monkeypatch, site_root):
    from articulous import config
    visits = []
    validate = config.validate_config

    def observe(value):
        visits.append(value)
        validate(value)

    monkeypatch.setattr(config, "validate_config", observe)
    main(["--dry-run", "--only", "rss"])
    assert len(visits) == 1


@pytest.mark.parametrize('arguments', [['--lang', 'zz'], ['--lang', 'en,fr'], ['--lang', 'en', '--lang', 'FR']])
def test_review28_44_unknown_language_fails_before_building(site_root, run_sitegen, arguments):
    result = run_sitegen(arguments, check=False)
    assert result.returncode != 0
    assert b'Unknown language' in result.stderr
    assert arguments[-1].encode() in result.stderr
    assert not (site_root / 'output').exists()
    assert not list(site_root.glob('*.articulous.lock'))


def test_review28_44_language_selection_uses_the_configured_vocabulary(tmp_path):
    from random import Random
    from articulous.config import normalize_configuration
    from articulous.configuration_contracts import BuildRequest, ConfigurationError

    languages = ['en', 'fr', 'pt_BR', 'es-419']
    config = {'site': {'languages': languages}}
    rng = Random(44)
    for name in languages:
        for suffix in ['', str(rng.randrange(100)), '.', ' ']:
            request = BuildRequest(only_langs=['en', name + suffix])
            if suffix:
                with pytest.raises(ConfigurationError, match='Unknown language'):
                    normalize_configuration(config, request, tmp_path)
            else:
                assert normalize_configuration(config, request, tmp_path)['site']['languages'] == languages


def test_logging_preserves_caller_handlers_and_previous_log_on_open_failure(tmp_path):
    root = logging.getLogger()
    caller = logging.FileHandler(tmp_path / 'caller.log')
    root.addHandler(caller)
    try:
        setup_logging({'logging': {'level': 'INFO', 'file': 'owned.log'}}, tmp_path)
        configured = root.handlers[:]
        (tmp_path / 'blocked').mkdir()
        with pytest.raises((OSError, ValueError)):
            setup_logging({'logging': {'level': 'ERROR', 'file': 'blocked'}}, tmp_path)
        assert root.handlers == configured
        assert root.level == logging.INFO
        logging.info('retained message')
        assert 'retained message' in (tmp_path / 'owned.log').read_text()
        assert 'retained message' in (tmp_path / 'caller.log').read_text()
        setup_logging({'logging': {'level': 'INFO', 'file': None}}, tmp_path)
        assert caller in root.handlers and caller.stream is not None
    finally:
        root.removeHandler(caller)
        caller.close()


def test_request_captures_ordered_cli_selections():
    from random import Random

    rng = Random(33076)
    for count in (1, 2, 8, 100):
        names = rng.choices(['articles', 'index', 'rss', 'tags'], k=count)
        args = parse_cli_args(['--only', ', ,'.join(names), '--lang', 'fr', '--lang', 'fr'])
        request = build_request(args)
        args.lang.clear()
        assert request.only_langs == ('fr',)
        assert request.only_sections == tuple(dict.fromkeys(names))
        with pytest.raises(ValueError, match='Unknown section'):
            build_request(parse_cli_args(['--only', f'{args.only},bad-{count}']))


def test_empty_selection_warning_uses_current_log(site_root, capsys):
    import json
    path = site_root / "config.json"
    cfg = json.loads(path.read_text())
    for name, level in [('first', 'ERROR'), ('second', 'WARNING')]:
        cfg['logging'] = {'level': level, 'file': f'{name}.log'}
        path.write_text(json.dumps(cfg))
        main(['--only', ', ', '--dry-run'])
    setup_logging({'logging': {'level': 'INFO', 'file': None}}, site_root)
    message = 'may prune stale outputs'
    assert capsys.readouterr().err.count(message) == 1
    assert message not in (site_root / 'first.log').read_text()
    assert (site_root / 'second.log').read_text().count(message) == 1


def test_cli_native_partial_build_ignores_unselected_stylesheets(site_root):
    xsl = site_root / 'xsl'
    (xsl / 'pages/rss.xsl').unlink()
    with pytest.raises(FileNotFoundError, match='rss.xsl'):
        main([])
    xsl.rename(site_root / 'disabled')
    main(['--only', 'search'])
    assert (site_root / 'output/search.json').is_file()
    with pytest.raises(FileNotFoundError, match='xsl_dir'):
        main(['--only', 'rss'])


def test_concurrent_logging_has_one_owned_pair(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(setup_logging, {'logging': {'level': 'INFO', 'file': f'{i}.log'}}, tmp_path)
                for i in range(12)]
        for job in jobs:
            job.result(timeout=5)
    handlers = logging.getLogger().handlers
    for kind in (_ConsoleLogHandler, _AppendLogHandler):
        assert sum(isinstance(h, kind) for h in handlers) == 1
    setup_logging({'logging': {'level': 'INFO', 'file': None}}, tmp_path)


def test_failed_retirement_closes_uninstalled_log(tmp_path, monkeypatch):
    from unittest.mock import Mock
    root = logging.getLogger()
    setup_logging({'logging': {'level': 'INFO', 'file': 'old.log'}}, tmp_path)
    old = next(h for h in root.handlers if isinstance(h, _AppendLogHandler))
    console = next(h for h in root.handlers if isinstance(h, _ConsoleLogHandler))
    monkeypatch.setattr(console, 'close', Mock(side_effect=OSError('retire')))
    opened = []
    original = _AppendLogHandler._open

    def remember(handler):
        opened.append(original(handler))
        return opened[-1]

    monkeypatch.setattr(_AppendLogHandler, '_open', remember)
    with pytest.raises(OSError, match='retire'):
        setup_logging({'logging': {'level': 'INFO', 'file': 'next.log'}}, tmp_path)
    assert old.stream is None
    assert opened[0].closed
    assert not any(isinstance(h, (_AppendLogHandler, _ConsoleLogHandler)) for h in root.handlers)
