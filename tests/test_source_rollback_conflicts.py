"""REVIEW-026: rollback may retire only the transaction's unchanged publication."""
from pathlib import Path
from unittest.mock import patch

import pytest

from articulous.source_transactions import source_transaction


def owner_change(target, kind):
    if kind == 'edit':
        target.write_bytes(b'owner edit')
    elif kind == 'replace':
        replacement = target.with_suffix('.replacement')
        replacement.write_bytes(b'published')
        replacement.replace(target)
    elif kind == 'remove':
        target.unlink()
    else:
        target.chmod(0o400)


@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('kind', ['edit', 'replace', 'permissions', 'remove'])
def test_review026_preserve_conflicting_target_and_backups(tmp_path, existing, kind):
    root = tmp_path / 'source'
    root.mkdir()
    target = root / 'a.xml'
    if existing:
        target.write_bytes(b'original')
    native_replace = Path.replace

    def fail_second(path, destination):
        if path.name == 'b.xml' and path.parent.name == 'new':
            owner_change(target, kind)
            raise OSError('second publication failed')
        return native_replace(path, destination)

    transaction = None
    with pytest.raises(RuntimeError, match='retained workspace'):
        with source_transaction(root) as transaction:
            transaction.write('a.xml', b'published', force=True)
            transaction.write('b.xml', b'second')
            with patch.object(Path, 'replace', fail_second):
                transaction.publish()
    if kind == 'remove':
        assert not target.exists()
    else:
        expected = b'owner edit' if kind == 'edit' else b'published'
        assert target.read_bytes() == expected
    assert transaction is not None
    assert transaction.recovery_required and transaction.workspace.is_dir()
    assert not hasattr(transaction, 'rollback')
    with pytest.raises(RuntimeError, match='closed'):
        transaction.publish()
    assert transaction.recovery_required
    if existing:
        assert (transaction.workspace / 'previous/a.xml').read_bytes() == b'original'
    assert not (root / 'b.xml').exists()


def test_review026_uncontended_new_target_is_removed(tmp_path):
    native_replace = Path.replace

    def fail_second(path, destination):
        if path.name == 'b.xml' and path.parent.name == 'new':
            raise OSError('second publication failed')
        return native_replace(path, destination)

    transaction = None
    with pytest.raises(OSError, match='second publication'):
        with source_transaction(tmp_path / 'source') as transaction:
            transaction.write('a.xml', b'published')
            transaction.write('b.xml', b'second')
            with patch.object(Path, 'replace', fail_second):
                transaction.publish()
    assert transaction is not None
    assert not transaction.workspace.exists()
    assert not (tmp_path / 'source').exists()


def test_rollback_retains_workspace_when_moved_original_is_missing(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir()
    target = root / 'a'
    target.write_bytes(b'old')
    replace = Path.replace
    transaction = None

    def lose_backup(path, destination):
        if path.name == 'b':
            assert transaction is not None
            (transaction.workspace / 'previous' / 'a').unlink()
            raise OSError('later installation failed')
        return replace(path, destination)

    monkeypatch.setattr(Path, 'replace', lose_backup)
    with pytest.raises(RuntimeError, match='retained workspace') as error:
        with source_transaction(root) as transaction:
            transaction.write('a', b'new', force=True)
            transaction.write('b', b'new')
    assert 'backup missing' in str(error.value.__cause__)
    assert transaction is not None
    assert transaction.workspace.is_dir()
    assert target.read_bytes() == b'new'


def test_rollback_reports_all_conflicts_and_publication_error(tmp_path, monkeypatch):
    transaction = None
    root = tmp_path / 'root'
    replace = Path.replace

    def fail_install(path, destination):
        if path.name == 'z':
            (root / 'a').write_bytes(b'owner edit')
            (root / 'b').write_bytes(b'other edit')
            raise OSError('last install failed')
        return replace(path, destination)

    monkeypatch.setattr(Path, 'replace', fail_install)
    with pytest.raises(RuntimeError, match='retained workspace') as caught:
        with source_transaction(root) as transaction:
            for name in ('a', 'b', 'z'):
                transaction.write(name, b'new')
    assert transaction is not None
    assert transaction.workspace.is_dir()
    assert str(caught.value.__context__) == 'last install failed'
    group = caught.value.__cause__
    assert isinstance(group, ExceptionGroup)
    assert [error.__notes__ for error in group.exceptions] == [
        [f'Failed to restore {root / "b"}'],
        [f'Failed to restore {root / "a"}'],
        [f'Failed to remove {root}'],
    ]
