"""XSLT render tasks and their bounded, weighted disk queue."""
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from functools import partial
import hashlib
from operator import call
from pathlib import Path
import os
import pickle
from struct import Struct
import tempfile
from typing import Optional, Protocol

from .articles import ArticleSnapshot
from .extensions import ModelInput, ModelProjection
from .filesystem import read_at, release_all
from .output_admission import OutputContext
from .runtime import WeightedTask, run_timed, update_cache
from .transform_contracts import TransformEngine


_TASK_FRAME = Struct(">QQ")


class TransformContext(OutputContext, Protocol):
    @property
    def dry_run(self) -> bool:
        ...

    @property
    def model_projection(self) -> ModelProjection | None:
        ...


@dataclass(frozen=True)
class TransformSpec:
    xml_input: Path | bytes | ArticleSnapshot
    xsl_path: Path
    output_path: Path
    cache_key: str
    fingerprint: tuple
    xml_base_uri: Optional[str] = None
    parameters: dict[str, str] = field(default_factory=dict)

    @property
    def relative_output(self) -> str:
        return self.fingerprint[3]


@dataclass(frozen=True)
class XsltTask:
    spec: TransformSpec
    engine: TransformEngine
    ctx: TransformContext
    cache: dict
    revision: str

    def __call__(self) -> None:
        run_timed(self.spec.cache_key, self._run)

    def _run(self) -> None:
        revision = self.engine.resolve_stylesheet_fingerprint(self.spec.xsl_path, self.revision)
        if self.ctx.dry_run:
            self._transform(self.admitted_input(), revision)
            return
        source, source_hash = self._model()
        self._transform(source, revision)
        fingerprint = (source_hash, str(revision), *self.spec.fingerprint[2:])
        update_cache(self.cache, self.spec.cache_key, fingerprint)

    def admitted_input(self):
        source = self.spec.xml_input
        if self.ctx.dry_run and not isinstance(source, Path):
            return b""
        return source

    def _transform(self, source, revision):
        self.engine.run(
            source,
            self.spec.xsl_path,
            self.spec.output_path,
            dry_run=self.ctx.dry_run,
            stylesheet_fingerprint=revision,
            xml_base_uri=self.spec.xml_base_uri,
            parameters=self.spec.parameters,
        )

    def _model(self):
        source = self.spec.xml_input
        if isinstance(source, ArticleSnapshot):
            source = source.read_bytes()
        if self.ctx.model_projection is None or not isinstance(source, bytes):
            return source, self.spec.fingerprint[0]
        model = ModelInput(source, self.spec.relative_output,
                           self.spec.parameters)
        source = self.ctx.model_projection(model)
        if not isinstance(source, bytes):
            raise ValueError('Model projection must return XML bytes')
        return source, hashlib.sha256(source).hexdigest()


def input_bytes(source):
    if isinstance(source, ArticleSnapshot):
        return source.size
    if isinstance(source, bytes):
        return len(source)
    return source.stat().st_size


class TaskQueue:
    def __init__(self, ctx: TransformContext, cache: dict):
        self._ctx = ctx
        self._cache = cache
        self._bindings: dict[tuple[int, int], tuple[TransformEngine, str]] = {}
        with ExitStack() as cleanup:
            self._file = cleanup.enter_context(tempfile.TemporaryFile(mode="w+b"))
            self._index = cleanup.enter_context(tempfile.TemporaryFile(mode="w+b"))
            cleanup.pop_all()
        self._count = 0

    def append(self, task: XsltTask) -> None:
        key = id(task.engine), id(task.revision)
        spec = task.spec
        if self._ctx.dry_run and not isinstance(spec.xml_input, Path):
            spec = replace(spec, xml_input=b"")
        charge = input_bytes(spec.xml_input)
        start = self._file.tell()
        index = self._index.tell()
        try:
            pickle.dump((key, spec), self._file)
            length = self._file.tell() - start
            self._index.write(_TASK_FRAME.pack(length, length + charge))
        except BaseException:
            self._rollback(start, index)
            raise
        self._bindings[key] = task.engine, task.revision
        self._count += 1

    def _rollback(self, start, index):
        try:
            for stream, offset in ((self._file, start), (self._index, index)):
                stream.seek(offset)
                stream.truncate()
        except BaseException:
            self.close()
            raise

    def extend(self, tasks) -> None:
        for task in tasks:
            self.append(task)

    def __len__(self) -> int:
        return self._count

    def _entry(self, stored):
        key, spec = stored
        engine, revision = self._bindings[key]
        return XsltTask(spec, engine, self._ctx, self._cache, revision)

    def __iter__(self):
        try:
            self._file.seek(0)
            for _ in range(self._count):
                yield self._entry(pickle.load(self._file))
        finally:
            self.close()

    def _run_at(self, offset, length):
        descriptor = self._file.fileno()
        payload = read_at(descriptor, length, offset)
        if len(payload) != length:
            raise ValueError("Task spool truncated")
        task = self._entry(pickle.loads(payload))
        del payload
        task()

    def admitted(self):
        self._file.flush()
        self._index.seek(0)
        offset = 0
        size = os.fstat(self._file.fileno()).st_size
        for number in range(1, self._count + 1):
            frame = self._index.read(_TASK_FRAME.size)
            if len(frame) != _TASK_FRAME.size:
                raise ValueError(f"Truncated task index frame {number}")
            length, weight = _TASK_FRAME.unpack(frame)
            if not length or weight < length or offset + length > size:
                raise ValueError(f"Invalid task index frame {number}")
            if number == self._count and offset + length != size:
                raise ValueError(f"Incomplete task index frame {number}")
            yield WeightedTask(weight, partial(self._run_at, offset, length))
            offset += length

    def close(self) -> None:
        self._bindings.clear()
        release_all(call, (self._file.close, self._index.close))
