"""Load and finalize incremental fingerprints and durable ownership under build locks."""
import logging
from pathlib import Path
from uuid import uuid4

from .cache_activity import CacheActivity
from .cache_store import cache_payload, finish_cache_update, selected_roots
from .incremental_outputs import can_prune_outputs
from .output_cache import LAST_USED_KEY, last_used, refresh_output_cache
from .ownership import load_ownership, ownership_file_matches, save_ownership
from .runtime import TrackedCache, load_cache, save_cache
from .translations import translation_history


def load_state(cli, ctx, selected):
    cache, roots = _load_build_cache(selected.path, ctx.output_dir, selected.partitioned)
    ownership = load_ownership(ctx.output_dir, allow_pending=can_prune_outputs(cli))
    if not ownership.generation or cache.get('__generation__') != ownership.generation:
        cache = TrackedCache((key, value) for key, value in cache.items() if key.startswith("__"))
        if selected.partitioned:
            cache.setdefault(LAST_USED_KEY, 0)
        cache['__generation__'] = uuid4().hex
    return cache, roots, ownership


def _load_build_cache(cache_path: Path, output_dir: Path, partitioned=False) -> tuple[TrackedCache, dict]:
    stored = load_cache(cache_path)
    root = str(output_dir.resolve())
    roots = selected_roots(stored, root, partitioned)
    data = roots.get(root)
    cache = TrackedCache(data if last_used(data) is not None else {})
    if "__routes__" in cache or "__outputs__" in cache:
        cache.clear()
    return cache, roots


def _published_translations(outputs, cache):
    if cache['__generation__'] == outputs.previous_generation:
        return outputs.previous_translations
    history = {key: pair for key, pair in outputs.previous_translations.items()
               if key not in outputs.planned and key in outputs.routes}
    history.update(translation_history(cache, outputs.planned))
    return history


def _save_fingerprints(ctx, cache, roots, selected):
    activity = CacheActivity(selected.path, selected.base)
    try:
        if not refresh_output_cache(roots, str(ctx.output_dir.resolve()), cache, ctx.cache_retention_days,
                                    activity, transfer=True):
            logging.debug("Cache unchanged — skipping save")
            return True
        activity.prepare_retirement()
    except OSError as error:
        logging.warning("Cache activity update failed: %s", error)
        return False
    return save_cache(selected.path, cache_payload(selected, roots))


def finalize(ctx, cache, roots, outputs, selected, checked_parents) -> None:
    outputs.paths.prune(ctx, cache, checked_parents)
    if not _save_fingerprints(ctx, cache, roots, selected):
        logging.warning("Cache save failed; retry without --only, --lang or --slug for recovery")
        return
    if not ownership_file_matches(ctx.output_dir, outputs.unchanged_file):
        save_ownership(ctx.output_dir, outputs.paths.current, routes=outputs.routes, generation=cache['__generation__'],
                       translations=_published_translations(outputs, cache))
    finish_cache_update(selected, ctx.cache_retention_days, ctx.partition_cache, roots=roots)
