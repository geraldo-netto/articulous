"""REVIEW-023: offline distribution installation outside the source checkout."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import sys
import venv
import zipfile

import idna
import lxml
import pytest

from articulous.browser_process import run_owned


pytestmark = pytest.mark.filterwarnings("error:.*filter extracted tar archives:DeprecationWarning")

ROOT = Path(__file__).resolve().parents[1]
BUILD_PYTHON = os.environ.get('ARTICULOUS_BUILD_PYTHON', sys.executable)


def command(arguments):
    try:
        return run_owned([str(value) for value in arguments], tooling=False).stdout.strip()
    except subprocess.CalledProcessError as error:
        detail = error.stderr or error.stdout or ''
        if isinstance(detail, bytes):
            detail = detail.decode(errors='replace')
        error.add_note(detail[-4096:])
        raise


def tracked_inputs(root):
    listing = command(['git', '-C', root, 'ls-files', '-z', '--cached'])
    return [Path(name) for name in listing.split('\0') if name]


def copy_inputs(root, destination):
    for name in tracked_inputs(root):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, target, follow_symlinks=False)


def package_inventory():
    return {name.relative_to('articulous').as_posix(): hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in tracked_inputs(ROOT) if name.parts[0] == 'articulous'}


def build_distribution(source, destination, hook):
    destination.mkdir()
    script = ('import os, sys; from setuptools import build_meta; '
              'os.chdir(sys.argv[1]); getattr(build_meta, sys.argv[3])(sys.argv[2])')
    command([BUILD_PYTHON, '-I', '-c', script, source, destination, hook])
    return next(destination.iterdir())


def unpack_source(archive, destination):
    destination.mkdir()
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            assert member.isfile() or member.isdir()
            assert (destination / member.name).resolve().is_relative_to(destination.resolve())
        if hasattr(tarfile, "data_filter"):
            source.extractall(destination, filter="data")
        else:
            source.extractall(destination)
    return next(destination.iterdir())


@pytest.fixture(scope='module')
def distributions(tmp_path_factory):
    command([BUILD_PYTHON, '-I', '-m', 'pip', '--version'])
    command([BUILD_PYTHON, '-I', '-c', 'from setuptools import build_meta'])
    workspace = tmp_path_factory.mktemp('distributions')
    source = workspace / 'source'
    copy_inputs(ROOT, source)
    with pytest.MonkeyPatch.context() as environment:
        environment.chdir(workspace)
        wheel = build_distribution(source, workspace / 'wheel', 'build_wheel')
        archive = build_distribution(source, workspace / 'sdist', 'build_sdist')
        extracted = unpack_source(archive, workspace / 'unpacked')
        rebuilt = build_distribution(extracted, workspace / 'rebuilt', 'build_wheel')
    return wheel, rebuilt


def require_wheel_inventory(wheel, expected):
    with zipfile.ZipFile(wheel) as archive:
        members = [name for name in archive.namelist() if not name.partition('/')[0].endswith('.dist-info')]
        assert all(name.startswith('articulous/') for name in members), 'unexpected wheel payload'
        assert len(set(members)) == len(members), 'duplicate package member'
        actual = {name.removeprefix('articulous/'): hashlib.sha256(archive.read(name)).hexdigest()
                  for name in members}
    assert actual == expected, 'REVIEW-023: distribution package bytes differ from source inventory'


def install_wheel(wheel, environment):
    venv.EnvBuilder(with_pip=False).create(environment)
    python = environment / 'bin/python'
    command([BUILD_PYTHON, '-I', '-m', 'pip', '--isolated', '--python', python,
             'install', '--no-index', '--no-deps', '--no-build-isolation',
             '--disable-pip-version-check', wheel])
    library = Path(command([python, '-I', '-c', "import sysconfig; print(sysconfig.get_path('purelib'))"]))
    for dependency in (idna, lxml):
        assert dependency.__file__ is not None
        shutil.copytree(Path(dependency.__file__).parent, library / dependency.__name__)
        metadata = importlib.metadata.distribution(dependency.__name__)
        assert metadata.files is not None
        record = next(path for path in metadata.files if path.name == 'METADATA')
        shutil.copytree(Path(str(metadata.locate_file(record))).parent, library / record.parent.name)
    return python


def require_installed_resources(python, workspace, expected):
    probe = workspace / 'probe.py'
    shutil.copyfile(ROOT / 'tests/tooling/installed-package.py', probe)
    inventory = workspace / 'expected.json'
    inventory.write_text(json.dumps(expected))
    result = json.loads(command([python, '-I', probe, inventory]))
    assert result['package'].startswith(str(python.parent.parent))
    assert result['tooling'] == 3
    assert result['code'] > 20
    assert result['search'] == 1


def require_installed_build(python, workspace):
    site = workspace / 'site'
    shutil.copytree(ROOT / 'tests/fixtures/site', site)
    with pytest.MonkeyPatch.context() as environment:
        environment.chdir(site)
        assert 'usage:' in command([python.parent / 'articulous', '--help'])
        assert 'usage:' in command([python.parent / 'articulous-preview', '--help'])
        command([python.parent / 'articulous'])
        output = site / 'output'
        assert (output / 'en/articles/first-post/index.html').is_file()
        assert (output / 'fr/articles/premier-article/index.html').is_file()
        assert (output / 'assets/style.css').read_bytes() == (site / 'assets/style.css').read_bytes()
        assert json.loads((output / 'search.json').read_text())
        command([python, '-I', '-m', 'articulous', '--force'])


@pytest.mark.parametrize('index', [0, 1], ids=['wheel', 'sdist-wheel'])
def test_review023_installed_distribution(distributions, tmp_path, monkeypatch, index):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('PYTHONPATH', raising=False)
    wheel = distributions[index]
    expected = package_inventory()
    require_wheel_inventory(wheel, expected)
    python = install_wheel(wheel, tmp_path / 'environment')
    require_installed_resources(python, tmp_path, expected)
    require_installed_build(python, tmp_path)


def test_review023_missing_resource_control(distributions):
    expected = package_inventory()
    expected['theme_assets/contracts/missing.d.ts'] = hashlib.sha256(b'missing').hexdigest()
    with pytest.raises(AssertionError, match='REVIEW-023'):
        require_wheel_inventory(distributions[0], expected)


@pytest.mark.parametrize("index", [0, 1])
def test_review29_12_wheel_requires_native_function_positions(distributions, index):
    from email.parser import BytesParser
    from packaging.requirements import Requirement
    wheel = distributions[index]
    with zipfile.ZipFile(wheel) as archive:
        metadata = next(name for name in archive.namelist() if name.endswith('.dist-info/METADATA'))
        requirements = BytesParser().parsebytes(archive.read(metadata)).get_all('Requires-Dist')
    assert requirements is not None
    dependencies = list(map(Requirement, requirements))
    _require_runtime_dependencies(dependencies)
    coverage = next(req for req in dependencies if req.name == 'coverage')
    assert '7.13.0' not in coverage.specifier
    assert '7.13.1' in coverage.specifier


def test_failed_distribution_command_shows_bounded_diagnostic():
    script = "import sys; sys.stderr.write('x' * 5000 + 'install failed'); sys.exit(2)"
    with pytest.raises(subprocess.CalledProcessError) as failed:
        command([sys.executable, '-I', '-c', script])
    note, = failed.value.__notes__
    assert len(note) == 4096 and note.endswith('install failed')


def test_duplicate_wheel_resource_is_rejected(tmp_path):
    wheel = tmp_path / 'duplicate.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        archive.writestr('articulous/a.py', b'first')
        with pytest.warns(UserWarning, match='Duplicate name'):
            archive.writestr('articulous/a.py', b'second')
    with pytest.raises(AssertionError, match='duplicate package member'):
        require_wheel_inventory(wheel, {'a.py': hashlib.sha256(b'second').hexdigest()})


def test_unexpected_tracked_package_is_detected(tmp_path):
    root = tmp_path / 'checkout'
    copy_inputs(ROOT, root)
    package = root / 'articulous_extra'
    package.mkdir()
    (package / '__init__.py').touch()
    command(['git', 'init', '-q', root])
    command(['git', '-C', root, 'add', '.'])
    source = tmp_path / 'release'
    copy_inputs(root, source)
    wheel = build_distribution(source, tmp_path / 'wheel', 'build_wheel')
    with pytest.raises(AssertionError, match='unexpected wheel payload'):
        require_wheel_inventory(wheel, package_inventory())


def _require_runtime_dependencies(dependencies):
    from packaging.requirements import Requirement

    required = {Requirement('idna>=3.10,<4'), Requirement('lxml>=5.0,<7')}
    assert {req for req in dependencies if req.marker is None} == required


@pytest.mark.parametrize('bad', ['', 'idna>=3.9,<4', 'idna>=3.10', 'idna>=3.10,<4; extra=="test"'])
def test_incomplete_runtime_declarations_are_rejected(bad):
    from packaging.requirements import Requirement

    dependencies = [Requirement('lxml>=5.0,<7')]
    if bad:
        dependencies.append(Requirement(bad))
    with pytest.raises(AssertionError):
        _require_runtime_dependencies(dependencies)
