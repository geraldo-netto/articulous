"""EDIT-001: source edits have their own transaction and resource owner."""
from pathlib import Path
from unittest.mock import patch

import pytest

from articulous.source_files import replace_file
from articulous.source_transactions import SourceChange, SourceTransaction, _rollback, fingerprint, source_transaction


def test_edit001_atomic_replace_and_writer_failure(tmp_path):
    target = tmp_path / 'nested/file'
    replace_file(target, lambda path: path.write_bytes(b'first'))
    target.chmod(0o640)
    replace_file(target, lambda path: path.write_bytes(b'second'))
    assert target.read_bytes() == b'second'
    assert target.stat().st_mode & 0o777 == 0o640
    with pytest.raises(OSError), patch.object(Path, 'replace', side_effect=OSError('replace')):
        replace_file(target, lambda path: path.write_bytes(b'partial'))
    assert list(target.parent.iterdir()) == [target]
    assert target.read_bytes() == b'second'


@pytest.mark.parametrize('kind', ['content', 'assets'])
def test_review28_57_build_cannot_discover_staged_replacement(tmp_path, kind):
    from articulous.articles import _discover_article_files
    from articulous.asset_mirror import _asset_manifest

    root = tmp_path / kind
    owner_dir = root / '.owner'
    owner_dir.mkdir(parents=True)
    target = owner_dir / ('entry.xml' if kind == 'content' else 'style.css')
    target.write_bytes(b'published')
    owner_file = owner_dir / '.articulous-source-stage-owner.xml'
    owner_file.write_bytes(b'owner file')
    def write(staged):
        staged.write_bytes(b'unpublished')
        if kind == 'content':
            assert list(_discover_article_files(root)) == [owner_file, target]
        else:
            assert set(_asset_manifest(root)) == {'.owner', '.owner/style.css', '.owner/' + owner_file.name}
        assert target.read_bytes() == b'published'
    replace_file(target, write)
    assert target.read_bytes() == b'unpublished'
    assert set(owner_dir.iterdir()) == {target, owner_file}


@pytest.mark.parametrize('pattern', ['**/*.xml', '*/*/*.xml'])
def test_review28_57_taxonomy_cannot_capture_another_writers_stage(tmp_path, pattern):
    from articulous.taxonomy_editing import _document_paths

    target = tmp_path / 'content' / 'article.xml'
    def write(staged):
        staged.write_bytes(b'<article/>')
        assert _document_paths(tmp_path, pattern) == []
    replace_file(target, write)


def test_review28_57_image_candidates_exclude_staged_replacement(tmp_path):
    from articulous.image_optimization import candidates

    target = tmp_path / 'photo.png'
    target.write_bytes(b'original')
    def write(staged):
        staged.write_bytes(b'smaller')
        assert list(candidates(tmp_path, 0, {'png'})) == [target]
    replace_file(target, write)


def test_source_publish_orders_final_paths_by_name(tmp_path):
    with source_transaction(tmp_path, final_paths=iter(('c', 'a', 'c'))) as transaction:
        for name in ('d', 'c', 'b', 'a'):
            transaction.write(name, b'new')
        assert transaction.changes() == list(map(Path, ('b', 'd', 'a', 'c')))


def test_edit001_commit_order_permissions_and_conflict(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    old = root / 'old.xml'
    old.write_bytes(b'old')
    old.chmod(0o640)
    with source_transaction(root, final_paths=('manifest.json',)) as transaction:
        transaction.write('old.xml', b'new', force=True)
        transaction.write('manifest.json', b'{}')
        transaction.write('new/nested.xml', b'new')
        assert transaction.changes()[-1] == Path('manifest.json')
    assert old.read_bytes() == b'new'
    assert old.stat().st_mode & 0o777 == 0o640
    with pytest.raises(ValueError, match='edited source'):
        with source_transaction(root) as transaction:
            transaction.write('old.xml', b'different')
    assert fingerprint(root / 'missing') is None


@pytest.mark.parametrize('relative', ['', '.', '..', '../x', '/absolute'])
def test_edit001_invalid_paths_preserve_source(tmp_path, relative):
    with source_transaction(tmp_path) as transaction:
        with pytest.raises(ValueError, match='Invalid source path'):
            transaction.write(relative, b'bad')
    assert not list(tmp_path.iterdir())


def test_edit001_changed_sources_and_symlinks_abort(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    target = root / 'old'
    target.write_bytes(b'old')
    with pytest.raises(ValueError, match='changed during staging'):
        with source_transaction(root) as transaction:
            transaction.capture('old')
            transaction.write('new', b'new')
            target.write_bytes(b'owner edit')
    assert not (root / 'new').exists()
    (root / 'link').symlink_to(target)
    with source_transaction(root) as transaction:
        with pytest.raises(ValueError, match='symlink'):
            transaction.capture('link')


def test_edit001_partial_publication_rolls_back(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    old = root / 'a'
    old.write_bytes(b'old')
    original = Path.replace
    def fail_install(path, destination):
        if path.name == 'b' and path.parent.name == 'new':
            raise OSError('install')
        return original(path, destination)
    with pytest.raises(OSError, match='install'):
        with source_transaction(root) as transaction:
            transaction.write('a', b'new', force=True)
            transaction.write('b', b'new')
            with patch.object(Path, 'replace', fail_install):
                transaction.publish()
    assert old.read_bytes() == b'old'
    assert not (root / 'b').exists()


def test_edit001_manual_recovery_retains_workspace(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    root = tmp_path / 'root'
    root.mkdir()
    backup = workspace / 'backup'
    backup.write_bytes(b'old')
    transaction = SourceTransaction(root, workspace)
    with patch.object(Path, 'replace', side_effect=OSError('restore')):
        with pytest.raises(RuntimeError, match='retained workspace'):
            _rollback(transaction.workspace, [SourceChange(root / 'old', backup, workspace / 'staged', True, None)], [])
    assert backup.read_bytes() == b'old'


def test_edit001_noop_repeated_capture_and_new_parent(tmp_path):
    root = tmp_path / 'absent/parent/source'
    with source_transaction(root) as transaction:
        transaction.write('file', b'new')
        assert transaction.capture('file') is None
    with source_transaction(root) as transaction:
        transaction.write('file', b'new')
        assert transaction.changes() == []


def test_forced_source_overwrite_skips_hashing_candidate_but_checks_staged_conflicts(tmp_path):
    (tmp_path / 'old').write_bytes(b'old')
    with source_transaction(tmp_path) as transaction:
        with patch('articulous.source_transactions.hashlib.sha256') as digest:
            transaction.write('old', b'first', force=True)
            transaction.write('old', b'second', force=True)
            digest.assert_not_called()
        transaction.write('new', b'first')
        with pytest.raises(ValueError, match='edited source'):
            transaction.write('new', b'second')
    assert (tmp_path / 'old').read_bytes() == b'second'
    assert (tmp_path / 'new').read_bytes() == b'first'


def test_edit001_publish_detects_late_change(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match='changed during publication'):
        with source_transaction(tmp_path) as transaction:
            transaction.write('new', b'new')
            monkeypatch.setattr(transaction, 'changes', lambda: [Path('new')])
            (tmp_path / 'new').write_bytes(b'owner edit')
    assert (tmp_path / 'new').read_bytes() == b'owner edit'


def test_edit001_rollback_directories_and_unmoved_original(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    transaction = SourceTransaction(tmp_path, workspace)
    empty = tmp_path / 'empty'
    empty.mkdir()
    _rollback(transaction.workspace, [SourceChange(tmp_path / 'original', workspace / 'missing', workspace / 'staged', True, None)], [empty])
    assert not empty.exists()
    with pytest.raises(RuntimeError, match='retained workspace'):
        _rollback(transaction.workspace, [], [tmp_path])


def test_edit001_cleanup_failures_report_without_losing_result(tmp_path, capsys):
    from articulous import source_files
    with patch.object(source_files.shutil, 'rmtree', side_effect=OSError('cleanup')):
        with source_transaction(tmp_path) as transaction:
            transaction.write('new', b'new')
    assert (tmp_path / 'new').read_bytes() == b'new'
    assert 'workspace cleanup failed' in capsys.readouterr().err
    with patch.object(source_files.shutil, 'rmtree', side_effect=OSError('cleanup')):
        replace_file(tmp_path / 'single', lambda path: path.write_bytes(b'single'))
    assert 'workspace cleanup failed' in capsys.readouterr().err


def test_edit001_constructor_failure_cleans_workspace(tmp_path):
    with patch('articulous.source_transactions.SourceTransaction', side_effect=RuntimeError('init')):
        with pytest.raises(RuntimeError, match='init'):
            with source_transaction(tmp_path):
                pytest.fail('constructor unexpectedly succeeded')
    assert not list(tmp_path.iterdir())


def test_edit001_failed_context_rollback_keeps_its_owner(tmp_path):
    from articulous import source_files
    def retained(transaction):
        transaction.recovery_required = True
        raise RuntimeError('retained')
    workspace = None
    with patch.object(SourceTransaction, 'publish', retained):
        with pytest.raises(RuntimeError, match='retained'):
            with source_transaction(tmp_path) as transaction:
                workspace = transaction.workspace
    assert workspace is not None
    assert workspace.exists()
    source_files.shutil.rmtree(workspace)


def test_edit001_replaced_workspace_identity_is_preserved(tmp_path):
    original = None
    with pytest.raises(ValueError, match='workspace identity'):
        with source_transaction(tmp_path / 'root') as transaction:
            original = transaction.workspace
            original.rename(tmp_path / 'retained')
            original.mkdir()
            (original / 'owner.txt').write_bytes(b'keep')
    assert original is not None
    assert (original / 'owner.txt').read_bytes() == b'keep'


@pytest.mark.parametrize('kind', ['fifo', 'directory'])
def test_review29_13_capture_rejects_special_files_before_blocking_open(tmp_path, kind):
    import os
    source = tmp_path / 'input.xml'
    if kind == 'fifo':
        os.mkfifo(source)
    else:
        source.mkdir()
    with source_transaction(tmp_path) as transaction:
        with patch.object(Path, 'open', side_effect=AssertionError('unguarded source open')):
            with pytest.raises(ValueError, match='regular file'):
                transaction.capture(source.name)
        assert not transaction.expected
    assert source.exists()


@pytest.mark.parametrize('existing', [False, True])
def test_review28_58_uncaptured_stage_file_rejects_entire_batch(tmp_path, existing):
    root = tmp_path / 'content'
    root.mkdir()
    target = root / 'manifest.json'
    if existing:
        target.write_bytes(b'owner')
    with pytest.raises(ValueError, match=r'capture.*manifest\.json'):
        with source_transaction(root) as transaction:
            transaction.write('other', b'captured')
            (transaction.stage / target.name).write_bytes(b'candidate')
    assert not (root / 'other').exists()
    assert target.exists() is existing
    if existing:
        assert target.read_bytes() == b'owner'
    assert not list(tmp_path.glob(".articulous-source-stage-*"))


def test_review28_58_captured_direct_stage_preserves_initial_generation(tmp_path):
    target = tmp_path / 'entry'
    with source_transaction(tmp_path) as transaction:
        transaction.capture(target.name)
        (transaction.stage / target.name).write_bytes(b'first')
    assert target.read_bytes() == b'first'
    with pytest.raises(ValueError, match='destination changed during staging'):
        with source_transaction(tmp_path) as transaction:
            transaction.capture(target.name)
            (transaction.stage / target.name).write_bytes(b'staged')
            target.write_bytes(b'concurrent')
    assert target.read_bytes() == b'concurrent'


@pytest.mark.parametrize('prefix', ['', 'custom-'])
def test_unpublished_transaction_is_hidden_from_discovery(tmp_path, prefix):
    from articulous.articles import _discover_article_files
    from articulous.image_optimization import candidates
    from articulous.asset_mirror import _asset_manifest
    from articulous.taxonomy_editing import _document_paths

    with pytest.raises(RuntimeError, match='rollback'):
        with source_transaction(tmp_path / 'en', prefix=prefix) as transaction:
            transaction.write('draft.xml', b'<article/>')
            transaction.write('cover.png', b'cover')
            assert list(_discover_article_files(tmp_path)) == []
            assert not _asset_manifest(tmp_path)
            assert list(candidates(tmp_path, 0, {'png'})) == []
            assert _document_paths(tmp_path, '**/*.xml') == []
            raise RuntimeError('rollback')
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('previous', [None, b'replacement', b'edited'])
def test_invalid_force_flags_leave_source_and_stage_unchanged(tmp_path, previous):
    import random

    root = tmp_path / 'sources'
    target = root / 'article.xml'
    if previous is not None:
        root.mkdir()
        target.write_bytes(previous)
    rng = random.Random(31)
    invalid = ['false', '', None, [], {}, 0, 1]
    invalid.extend(rng.randint(-1000, 1000) for _ in range(32))
    with source_transaction(root) as transaction:
        for value in invalid:
            with pytest.raises(ValueError, match='force must be a boolean'):
                transaction.write('article.xml', b'replacement', force=value)
        assert not transaction.expected
        assert list(transaction.stage.iterdir()) == []
        if previous == b'edited':
            with pytest.raises(ValueError, match='Refusing to overwrite'):
                transaction.write('article.xml', b'replacement', force=False)
        else:
            transaction.write('article.xml', b'replacement', force=False)
        transaction.write('article.xml', b'replacement', force=True)
    assert target.read_bytes() == b'replacement'


@pytest.mark.parametrize('kind', ['fifo', 'symlink', 'dangling', 'directory'])
def test_unexpected_staged_types_are_rejected_before_publication(tmp_path, kind):
    import os
    from contextlib import nullcontext

    root = tmp_path / 'source'
    outcome = nullcontext() if kind == 'directory' else pytest.raises(ValueError, match='Unsupported staged')
    with outcome, source_transaction(root) as transaction:
        transaction.write('valid.xml', b'<valid/>')
        other = transaction.stage / 'other'
        makers = {'fifo': lambda: os.mkfifo(other), 'symlink': lambda: other.symlink_to('valid.xml'),
                  'dangling': lambda: other.symlink_to('missing'), 'directory': other.mkdir}
        makers[kind]()
    assert (root / 'valid.xml').exists() == (kind == 'directory')


def test_capture_bytes_binds_bytes_to_publication_generation(tmp_path):
    root = tmp_path / 'sources'
    root.mkdir()
    target = root / 'article.xml'
    target.write_bytes(b'old')
    with pytest.raises(ValueError, match='changed during staging'):
        with source_transaction(root) as transaction:
            content, digest = transaction.capture_bytes('article.xml')
            assert content == b'old'
            assert digest == transaction.capture('article.xml')
            transaction.write('article.xml', b'new', force=True)
            target.write_bytes(b'owner edit')
            with pytest.raises(ValueError, match='changed during staging'):
                transaction.capture_bytes('article.xml')
    assert target.read_bytes() == b'owner edit'


def test_explicit_publication_closes_source_transaction(tmp_path):
    with source_transaction(tmp_path) as transaction:
        transaction.write('file', b'early')
        transaction.publish()
        assert (tmp_path / 'file').read_bytes() == b'early'
        with pytest.raises(RuntimeError, match='closed'):
            transaction.publish()
        with pytest.raises(RuntimeError, match='closed'):
            transaction.capture_bytes('file')
    with pytest.raises(RuntimeError, match='closed'):
        transaction.write('file', b'late', force=True)
    assert not transaction.workspace.exists()


def test_abandoned_source_transaction_cannot_resume(tmp_path):
    transaction = None
    with pytest.raises(ValueError, match='abort'):
        with source_transaction(tmp_path) as transaction:
            raise ValueError('abort')
    assert transaction is not None
    with pytest.raises(RuntimeError, match='closed'):
        transaction.write('file', b'late')
    assert not transaction.workspace.exists()


def test_stable_staged_bytes_hashed_once_for_new_and_existing_files(tmp_path):
    import hashlib

    (tmp_path / 'old').write_bytes(b'old')
    observed = []
    digest = hashlib.file_digest

    def track(source, algorithm):
        observed.append(Path(source.name))
        return digest(source, algorithm)

    with patch('articulous.source_transactions.hashlib.file_digest', track):
        with source_transaction(tmp_path) as transaction:
            transaction.write('old', b'first', force=True)
            transaction.write('old', b'second', force=True)
            transaction.capture('direct')
            (transaction.stage / 'direct').write_bytes(b'direct')
    assert observed.count(transaction.stage / 'old') == 1
    assert observed.count(transaction.stage / 'direct') == 1
    assert (tmp_path / 'old').read_bytes() == b'second'


def test_rollback_rechecks_direct_stage_changed_after_planning(tmp_path, monkeypatch):
    (tmp_path / 'a').write_bytes(b'old')
    replace = Path.replace

    def fail_last(path, target):
        if path.name == 'b':
            raise OSError('final publication failed')
        return replace(path, target)

    with pytest.raises(OSError, match='final publication failed'):
        with source_transaction(tmp_path) as transaction:
            transaction.write('a', b'candidate', force=True)
            transaction.write('b', b'last')
            changes = transaction.changes

            def modify():
                result = changes()
                (transaction.stage / 'a').write_bytes(b'updated')
                return result

            monkeypatch.setattr(transaction, 'changes', modify)
            monkeypatch.setattr(Path, 'replace', fail_last)
    assert (tmp_path / 'a').read_bytes() == b'old'


@pytest.mark.parametrize('previous', [None, b'complete'])
def test_caught_staging_error_cannot_publish_partial_bytes(tmp_path, previous):
    from contextlib import contextmanager

    @contextmanager
    def fail_close(path, *args, **kwargs):
        with open(path, *args, **kwargs) as stream:
            yield stream
        path.write_bytes(b'partial')
        raise OSError('flush')

    with source_transaction(tmp_path) as tx:
        if previous:
            tx.write('file', previous)
        with patch('articulous.source_transactions.open', fail_close):
            with pytest.raises(OSError, match='flush'):
                tx.write('file', b'replacement', force=True)
        tx.write('next', b'complete')
    assert (tmp_path / 'next').read_bytes() == b'complete'
    target = tmp_path / 'file'
    assert (target.read_bytes() if target.exists() else None) == previous


def test_fuzz_final_paths_before_staging(tmp_path):
    import random

    invalid = ['manifest.json', b'a', Path('x'), [''], ['.'], ['/out'], ['nul\0name']]
    rng = random.Random(45)
    invalid.extend(['dir/' * rng.randrange(8) + '../x'] for _ in range(25))
    for paths in invalid:
        with pytest.raises(ValueError), source_transaction(tmp_path, final_paths=paths):
            pytest.fail('invalid final path admitted')
    with source_transaction(tmp_path, final_paths=['a/f', Path('b/f')]) as tx:
        for path in ('a/f', 'b/f', 'z'):
            tx.write(path, b'file')
        assert tx.changes() == [Path('z'), Path('a/f'), Path('b/f')]
