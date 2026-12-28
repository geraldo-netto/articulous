"""ASSET-001: explicit image maintenance and its installed native adapter."""
from contextlib import contextmanager
import subprocess
from unittest.mock import patch

import pytest

from articulous.backends.imagemagick import ImageMagick
from articulous.image_contracts import validate_options
from articulous.image_optimization import candidates, image_lock_path, optimize


class FakeImages:
    def __init__(self, scratch, content):
        self.scratch = scratch
        self.content = content
        self.closed = False

    @contextmanager
    def workspace(self):
        try:
            yield self.scratch
        finally:
            self.closed = True

    def dimensions(self, path):
        return 100, 80

    def shrink(self, path, target, largest, quality):
        target.write_bytes(self.content)


@pytest.mark.parametrize('apply,content', [(False, b'new'), (True, b'new'), (True, b'larger-than-original')])
def test_asset001_report_apply_and_unchanged(tmp_path, apply, content):
    root = tmp_path / 'images'
    root.mkdir()
    source = root / 'photo.jpg'
    source.write_bytes(b'original')
    (root / 'folder.jpg').mkdir()
    backend = FakeImages(tmp_path, content)
    results = list(optimize(root, backend, largest=1, quality=82, threshold=0,
                            kinds={'jpeg'}, apply=apply))
    assert backend.closed
    assert results[0].before == 8
    assert results[0].after == min(8, len(content))
    assert source.read_bytes() == (content if apply and len(content) < 8 else b'original')
    assert list(candidates(root, 100, {'png'})) == []


@pytest.mark.parametrize('values', [(0, 82, 0), (True, 82, 0), (1, -1, 0), (1, 101, 0),
                                   (1, None, 0), (1, 82, -1), (1, 82, True)])
def test_asset001_invalid_bounds_have_no_effect(tmp_path, values):
    with pytest.raises(ValueError):
        validate_options(*values)
    with patch('articulous.backends.imagemagick.run_owned') as run:
        with pytest.raises(ValueError):
            list(optimize(tmp_path, FakeImages(tmp_path, b'new'), largest=values[0],
                          quality=values[1], threshold=values[2], kinds={'jpeg'}))
        run.assert_not_called()


@pytest.mark.parametrize('suffix,count', [('jpg', 1), ('png', 2)])
def test_asset001_process_contract(tmp_path, suffix, count):
    backend = ImageMagick()
    with patch('articulous.backends.imagemagick.run_owned') as run:
        backend.shrink(tmp_path / ('a.' + suffix), tmp_path / ('b.' + suffix), 1, 100)
    assert run.call_count == count


def test_asset001_native_dimensions_bounds_and_cleanup(tmp_path):
    source = tmp_path / 'native.png'
    subprocess.run(['convert', '-size', '16x8', 'xc:red', str(source)], check=True)
    backend = ImageMagick()
    assert backend.dimensions(source) == (16, 8)
    with backend.workspace() as scratch:
        target = scratch / 'small.png'
        backend.shrink(source, target, 4, 80)
        assert backend.dimensions(target) == (4, 2)
    assert not scratch.exists()


def test_asset001_conversion_failure_closes_workspace(tmp_path):
    root = tmp_path / 'images'
    root.mkdir()
    (root / 'photo.jpg').write_bytes(b'keep')
    backend = FakeImages(tmp_path, b'new')
    with patch.object(backend, 'shrink', side_effect=OSError('conversion')):
        with pytest.raises(OSError, match='conversion'):
            list(optimize(root, backend, largest=1, quality=82, threshold=0, kinds={'jpeg'}))
    assert backend.closed
    assert (root / 'photo.jpg').read_bytes() == b'keep'


def test_asset001_native_jpeg_orientation_and_format(tmp_path):
    import struct
    source = tmp_path / 'oriented.jpg'
    subprocess.run(['convert', '-size', '16x8', 'xc:red', str(source)], check=True)
    original = source.read_bytes()
    tiff = b'II' + struct.pack('<HIH', 42, 8, 1)
    tiff += struct.pack('<HHIHHI', 0x112, 3, 1, 6, 0, 0)
    exif = b'Exif\0\0' + tiff
    source.write_bytes(original[:2] + b'\xff\xe1' + struct.pack('>H', len(exif) + 2) + exif + original[2:])
    backend = ImageMagick()
    with backend.workspace() as scratch:
        target = scratch / 'oriented.jpg'
        backend.shrink(source, target, 4, 82)
        assert backend.dimensions(target) == (2, 4)
        assert target.read_bytes().startswith(b'\xff\xd8')
        assert b'Exif' not in target.read_bytes()


def test_asset001_invalid_native_bounds_never_launch(tmp_path):
    with patch('articulous.backends.imagemagick.run_owned') as run:
        with pytest.raises(ValueError):
            ImageMagick().shrink(tmp_path / 'a.jpg', tmp_path / 'b.jpg', 0, 82)
    run.assert_not_called()


def image_case(tmp_path):
    root = tmp_path / 'images'
    root.mkdir()
    source = root / 'photo.jpg'
    source.write_bytes(b'original source')
    return root, source, FakeImages(tmp_path, b'new')


def apply_images(root, backend):
    return list(optimize(root, backend, largest=1, quality=82, threshold=0,
                         kinds={'jpeg'}, apply=True))


def mutate_image(source, change):
    if change == 'delete':
        source.unlink()
    elif change == 'replace':
        replacement = source.with_suffix('.replacement')
        replacement.write_bytes(source.read_bytes())
        replacement.replace(source)
    else:
        source.write_bytes(b'concurrent owner edit')


@pytest.mark.parametrize('change', ['edit', 'delete', 'replace'])
def test_review012_conversion_rejects_changed_generation(tmp_path, change):
    root, source, backend = image_case(tmp_path)
    shrink = backend.shrink

    def concurrent_change(*args):
        shrink(*args)
        mutate_image(source, change)

    with patch.object(backend, 'shrink', side_effect=concurrent_change):
        with pytest.raises(ValueError, match='changed during optimization'):
            apply_images(root, backend)
    assert backend.closed
    assert not list(root.glob('.photo.jpg-*'))
    if change == 'delete':
        assert not source.exists()
    else:
        expected = b'original source' if change == 'replace' else b'concurrent owner edit'
        assert source.read_bytes() == expected


def test_review012_rechecks_after_copy_and_releases_lock(tmp_path):
    import shutil
    from articulous.resource_locks import resource_lock
    root, source, backend = image_case(tmp_path)
    copy = shutil.copyfile

    def concurrent_copy(*args):
        copy(*args)
        source.write_bytes(b'late owner edit')

    with patch('articulous.image_optimization.shutil.copyfile', side_effect=concurrent_copy):
        with pytest.raises(ValueError, match='changed during optimization'):
            apply_images(root, backend)
    assert source.read_bytes() == b'late owner edit'
    assert backend.closed
    assert not list(root.glob('.photo.jpg-*'))
    with resource_lock(image_lock_path(source)):
        with pytest.raises(RuntimeError, match='Resource lock is held'):
            apply_images(root, backend)
    assert source.read_bytes() == b'late owner edit'
    assert apply_images(root, backend)[0].after == 3


def test_review012_rejects_symlink_sources(tmp_path):
    root, source, backend = image_case(tmp_path)
    target = root / 'owner'
    source.rename(target)
    source.symlink_to(target)
    with pytest.raises(ValueError, match='regular file'):
        apply_images(root, backend)
    assert backend.closed
    assert target.read_bytes() == b'original source'


def test_review012_content_and_metadata_are_both_checked(tmp_path):
    from articulous.image_optimization import image_generation, require_image
    _, source, _ = image_case(tmp_path)
    generation = image_generation(source)
    with patch('articulous.image_optimization.fingerprint', return_value=b'wrong'):
        with pytest.raises(ValueError, match='changed during optimization'):
            require_image(source, generation, b'expected')
    with patch('articulous.image_optimization.image_generation', side_effect=[generation, None]):
        with pytest.raises(ValueError, match='changed during optimization'):
            require_image(source, generation, __import__('hashlib').sha256(source.read_bytes()).digest())


def test_review28_28_build_excludes_source_locks_and_prunes_old_copies(site_root, seo_config, tmp_path):
    from articulous.pipeline import run_build
    from articulous.resource_locks import resource_lock

    cli, config = seo_config
    source = site_root / 'assets/images'
    source.mkdir()
    (source / 'photo.jpg').write_bytes(b'original')
    (source / '.thumbnail').write_bytes(b'ordinary hidden asset')
    result, = optimize(source, FakeImages(tmp_path, b'new'), largest=1, quality=82,
                       threshold=0, kinds={'jpeg'}, apply=True)
    assert result.after == 3
    lock = image_lock_path(source / 'photo.jpg')
    identity = lock.stat().st_ino
    run_build(cli, config, site_root)
    mirrored = site_root / 'output/assets/images'
    assert not (mirrored / lock.name).exists()
    (mirrored / lock.name).write_bytes(b'previously mirrored lock')
    with resource_lock(lock):
        run_build(cli, config, site_root)
        assert not (mirrored / lock.name).exists()
        assert lock.stat().st_ino == identity
    assert (mirrored / '.thumbnail').read_bytes() == b'ordinary hidden asset'
    assert (mirrored / 'photo.jpg').read_bytes() == b'new'


@pytest.mark.parametrize('name', [
    '50%discount.jpg', '-resize.jpg', 'source[0].jpg', 'question?.jpg',
    'label:note.jpg', '@list.jpg', 'quote" name.jpg', 'literal*.jpg', '雪.png',
])
def test_review28_31_literal_image_names_in_native_batch(tmp_path, monkeypatch, name):
    from pathlib import Path

    root = tmp_path / 'assets'
    root.mkdir()
    monkeypatch.chdir(root)
    source = Path(name)
    encoded = subprocess.check_output(['convert', '-size', '16x8', 'xc:red', source.suffix[1:] + ':-'])
    source.write_bytes(encoded)
    results = list(optimize(Path('.'), ImageMagick(), largest=4, quality=80,
                            threshold=0, kinds={'png', 'jpeg'}))
    assert [(result.path, result.width, result.height) for result in results] == [(source, 16, 8)]
    assert source.read_bytes() == encoded


@pytest.mark.parametrize('suffix', ['png', 'jpg'])
def test_review28_31_literal_source_and_target_in_special_directories(tmp_path, monkeypatch, suffix):
    import tempfile

    directory = tmp_path / 'scratch with %d and [x]'
    directory.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(directory))
    source = directory / f'original*.{suffix}'
    source.write_bytes(subprocess.check_output(['convert', '-size', '12x6', 'xc:red', suffix + ':-']))
    target = directory / f'resized%d.{suffix}'
    ImageMagick().shrink(source, target, 4, 82)
    assert ImageMagick().dimensions(target) == (4, 2)
    assert set(directory.iterdir()) == {target, source}


def test_review28_31_missing_glob_source_cannot_select_another_file(tmp_path):
    source = tmp_path / 'real.jpg'
    source.write_bytes(subprocess.check_output(['convert', '-size', '12x6', 'xc:red', 'jpg:-']))
    missing = tmp_path / '*.jpg'
    target = tmp_path / 'converted.jpg'
    with pytest.raises(subprocess.CalledProcessError):
        ImageMagick().dimensions(missing)
    with pytest.raises(subprocess.CalledProcessError):
        ImageMagick().shrink(missing, target, 4, 82)
    assert not target.exists()


def test_review28_31_seeded_literal_names_and_extensionless_input(tmp_path):
    import random

    rng = random.Random(2831)
    content = subprocess.check_output(['convert', '-size', '5x3', 'xc:blue', 'png:-'])
    for _ in range(20):
        name = 'sample' + ''.join(rng.choices('%d-[]?*.雪= @#', k=7))
        source = tmp_path / name
        source.write_bytes(content)
        assert ImageMagick().dimensions(source) == (5, 3)


@pytest.mark.parametrize('apply', [False, True])
def test_audit1121_01_empty_conversion_preserves_source(tmp_path, apply):
    root = tmp_path / 'images'
    root.mkdir()
    source = root / 'photo.jpg'
    source.write_bytes(b'original')
    backend = FakeImages(tmp_path, b'')
    try:
        with pytest.raises(ValueError, match='empty'):
            list(optimize(root, backend, largest=1, quality=82, threshold=0, kinds={'jpeg'}, apply=apply))
    finally:
        assert source.read_bytes() == b'original'
        assert backend.closed


def test_audit1121_05_discovers_only_selected_image_files(tmp_path, monkeypatch):
    for name in ('z.jpg', 'a.jpg', 'ignore.png', 'notes.txt'):
        (tmp_path / name).write_bytes(b'image')
    source_type = type(tmp_path)
    stat = source_type.stat
    checked = []

    def observe(path, **kwargs):
        checked.append(path.name)
        return stat(path, **kwargs)

    monkeypatch.setattr(source_type, 'stat', observe)
    assert [p.name for p in candidates(tmp_path, 5, {'jpeg'})] == ['a.jpg', 'z.jpg']
    assert sorted(checked) == ['a.jpg', 'z.jpg']


def test_candidate_discovery_skips_vanished_files_and_symlink_loops(tmp_path):
    vanished = tmp_path / 'gone.png'
    loop = tmp_path / 'loop.png'
    loop.symlink_to(loop)
    with patch('articulous.image_optimization._ordered_files', return_value=iter((vanished, loop))):
        assert list(candidates(tmp_path, 0, {'png'})) == []


def test_candidate_discovery_preserves_pathlib_error_policy(tmp_path):
    from articulous.image_optimization import _large_enough

    photo = tmp_path / 'image.jpg'
    photo.touch()
    with patch.object(type(photo), 'stat', side_effect=[PermissionError(), photo.stat()]):
        with pytest.raises(PermissionError):
            _large_enough(photo, 0)


def test_invalid_apply_flags_never_open_workspace(tmp_path):
    import random

    rng = random.Random(30)
    backend = FakeImages(tmp_path, b'new')
    invalid = [None, [], {}, object(), 'false', 0, 1, 0.0]
    invalid.extend(rng.randrange(-1000, 1000) for _ in range(32))
    with patch.object(backend, 'workspace') as workspace:
        for value in invalid:
            with pytest.raises(ValueError, match='apply must be a boolean'):
                list(optimize(tmp_path, backend, largest=1, quality=82, threshold=0, kinds={'png'}, apply=value))
        workspace.assert_not_called()


def test_image_apply_accepts_a_maximum_length_multibyte_name(tmp_path):
    import os

    root = tmp_path / 'images'
    root.mkdir()
    limit = os.pathconf(root, 'PC_NAME_MAX')
    pairs, extra = divmod(limit - len('.png'), 2)
    image = root / ('é' * pairs + 'x' * extra + '.png')
    image.write_bytes(b'original')
    backend = FakeImages(tmp_path, b'new')
    result, = optimize(root, backend, largest=1, quality=82, threshold=0, kinds={'png'}, apply=True)
    assert result.path == image
    assert image.read_bytes() == b'new'
    assert set(root.iterdir()) == {image, image_lock_path(image)}


def test_image_kind_selection_validates_before_workspace(tmp_path):
    import random

    rng = random.Random(160)
    invalid = [None, 'png', {'png', None}, [['png']], {'png': True}]
    invalid.extend({'png', rng.randrange(-128, 128)} for _ in range(32))
    backend = FakeImages(tmp_path, b'new')
    with patch.object(backend, 'workspace') as workspace:
        for value in invalid:
            with pytest.raises(ValueError, match='supported image kinds'):
                list(optimize(tmp_path, backend, largest=1, quality=82, threshold=0, kinds=value))
        workspace.assert_not_called()
    for name in ('cover.png', 'photo.jpg', 'config.json', 'style.css'):
        (tmp_path / name).write_bytes(b'data')
    assert list(candidates(tmp_path, 0, set())) == []
    assert list(candidates(tmp_path, 0, {'png'})) == [tmp_path / 'cover.png']


def test_image_admission_hashes_once_and_checks_generation(tmp_path):
    from articulous.image_optimization import fingerprint

    root, source, backend = image_case(tmp_path)
    with patch('articulous.image_optimization.fingerprint', wraps=fingerprint) as measured:
        apply_images(root, backend)
        assert [call.args for call in measured.call_args_list] == [(source,)] * 2

    def change_during_capture(path):
        digest = fingerprint(path)
        path.write_bytes(b'changed generation')
        return digest

    with patch('articulous.image_optimization.fingerprint', side_effect=change_during_capture):
        with patch.object(backend, 'dimensions') as dimensions:
            with pytest.raises(ValueError, match='changed during optimization'):
                apply_images(root, backend)
            dimensions.assert_not_called()


def test_image_deleted_between_admission_hash_and_stat(tmp_path):
    from articulous.image_optimization import fingerprint

    root, source, backend = image_case(tmp_path)

    def disappear(path):
        digest = fingerprint(path)
        path.unlink()
        return digest

    with patch('articulous.image_optimization.fingerprint', side_effect=disappear):
        with pytest.raises(ValueError, match='changed during optimization'):
            apply_images(root, backend)
    assert not source.exists()


def test_review31_069_documented_lock_blocks_apply_in_another_process(tmp_path):
    from pathlib import Path
    import select
    import sys

    root, source, backend = image_case(tmp_path)
    writer = """
from pathlib import Path
import sys
from articulous.image_optimization import image_lock_path
from articulous.resource_locks import resource_lock

source = Path(sys.argv[1])
with resource_lock(image_lock_path(source)):
    print('locked', flush=True)
    sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, '-c', writer, str(source)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parents[1]) as process:
        assert process.stdout is not None
        try:
            available, _, _ = select.select([process.stdout], [], [], 15)
            assert available and process.stdout.readline() == 'locked\n'
            with pytest.raises(RuntimeError, match='Resource lock is held'):
                apply_images(root, backend)
            assert source.read_bytes() == b'original source'
        finally:
            try:
                process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
    assert process.returncode == 0
    assert apply_images(root, backend)[0].after == 3
    assert source.read_bytes() == b'new'


def test_identify_dimension_boundaries(tmp_path):
    import random

    rng = random.Random(33065)
    source = tmp_path / 'example.png'
    invalid = ['', '1', '1 1 1', 'invalid 1 1', '1 0', '1_2 3', '１ 2', '1 -2', 'x 2']
    with patch('articulous.backends.imagemagick.run_owned') as run:
        for _ in range(32):
            a = rng.randint(1, 2**31)
            invalid.append(f'{a} {rng.randint(-2**31, 0)}')
            run.return_value.stdout = f'1 {a}\n'
            assert ImageMagick().dimensions(source) == (1, a)
        for malformed in invalid:
            run.return_value.stdout = malformed
            with pytest.raises(ValueError, match='example.png'):
                ImageMagick().dimensions(source)


@pytest.mark.parametrize('empty', [set(), frozenset(), (), []])
def test_empty_image_selection_skips_discovery_and_backend(tmp_path, empty):
    missing = tmp_path / 'missing'
    backend = FakeImages(tmp_path, b'')
    with patch.object(backend, 'workspace', side_effect=AssertionError):
        assert list(candidates(missing, 1, empty)) == []
        assert list(optimize(missing, backend, largest=200, quality=80, threshold=1, kinds=empty)) == []
        with pytest.raises(ValueError):
            list(optimize(missing, backend, largest=0, quality=80, threshold=1, kinds=empty))


def test_image_candidates_are_lazy_and_ordered_by_path_components(tmp_path):
    import os

    paths = [tmp_path / name for name in ('z/a.jpg', 'a/z.jpg', 'a.jpg', 'a/b/c.jpg', 'a/b.JPG')]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / 'link').symlink_to(tmp_path / 'a', target_is_directory=True)
    with patch('articulous.image_optimization.os.scandir', wraps=os.scandir) as scans:
        images = candidates(tmp_path, 0, {'jpeg'})
        first = next(images)
        assert len(scans.call_args_list) == 3
        assert [first, *images] == sorted(paths)
        assert len(scans.call_args_list) == 4


@pytest.mark.parametrize('recheck', [False, True])
@pytest.mark.parametrize('step', ['first', 'hash', 'last'])
def test_observation_failure_stops_image_processing(tmp_path, recheck, step):
    from articulous.image_optimization import _capture_image, image_generation, require_image
    from articulous.source_transactions import fingerprint

    path = tmp_path / 'source.jpg'
    path.write_bytes(b'original')
    generation = image_generation(path)
    digest = fingerprint(path)
    reads = [FileNotFoundError()] if step == 'first' else [generation, FileNotFoundError()]
    with patch('articulous.image_optimization.image_generation', side_effect=reads):
        with patch('articulous.image_optimization.fingerprint', return_value=None if step == 'hash' else digest):
            with pytest.raises(ValueError, match='changed during optimization'):
                if recheck:
                    require_image(path, generation, digest)
                else:
                    _capture_image(path)
    assert path.read_bytes() == b'original'


def test_candidate_threshold_domain_and_exact_size(tmp_path):
    import random

    rng = random.Random(31065)
    photo = tmp_path / 'image.png'
    for _ in range(50):
        with pytest.raises(ValueError, match='nonnegative integer'):
            list(candidates(tmp_path / 'absent', -rng.randrange(1, 2**64), {'png'}))
    for size in (0, 1, 1024, *[rng.randrange(1024) for _ in range(12)]):
        photo.write_bytes(rng.randbytes(size))
        assert list(candidates(tmp_path, size, {'png'})) == [photo]
        assert list(candidates(tmp_path, size + 1, {'png'})) == []


@pytest.mark.parametrize('threshold', [None, '', False, True, 0.0, []])
def test_candidate_threshold_rejects_non_integers(tmp_path, threshold):
    with pytest.raises(ValueError, match='nonnegative integer'):
        list(candidates(tmp_path / 'absent', threshold, {'png'}))


def test_fuzz_image_kind_snapshot(tmp_path):
    import random

    root, _, backend = image_case(tmp_path)
    other = root / 'second.jpg'
    other.write_bytes(b'original')
    rng = random.Random(47)
    for invalid in [None, [], ''] + [str(rng.randrange(100)) for _ in range(10)]:
        with pytest.raises(ValueError, match='supported'):
            list(candidates(root, 0, ['jpeg', invalid]))
    kinds = ['jpeg']
    paths = candidates(root, 0, kinds)
    results = optimize(root, backend, largest=1, quality=82, threshold=0, kinds=kinds, apply=True)
    assert next(paths) == next(results).path
    kinds[:] = ['invalid']
    assert list(paths) == [other]
    assert [r.path for r in results] == [other]
    assert other.read_bytes() == b'new'


@pytest.mark.parametrize('apply,size', [(True, 1), (False, 1), (True, 20)])
def test_optimization_reads_source_twice(tmp_path, apply, size):
    from articulous.source_transactions import fingerprint

    root, source, backend = image_case(tmp_path)
    backend.content = b'x' * size
    with patch('articulous.image_optimization.fingerprint', wraps=fingerprint) as read:
        result, = optimize(root, backend, largest=1, quality=82, threshold=0, kinds={'jpeg'}, apply=apply)
    assert [call.args for call in read.call_args_list] == [(source,), (source,)]
    assert result.before * read.call_count == 2 * len(b'original source')
