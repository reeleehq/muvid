# muvid.footage.align_cache

Remember what an alignment run was computed from, so an unchanged re-run is free (muvid#17).

`align` listens to every clip against the song, which is the slow step of the footage
pipeline, and it used to repeat that on every call. A run’s inputs are the song’s content
hash, each clip’s content hash (keyed by `clip_id`: the records are) and the aligner’s
tunables; if all three are what the last run recorded AND `alignments.json` is still the
very file that run wrote, re-measuring can only reproduce it. That last condition is what
makes this safe next to the other writers (`set_offset`, `clear_offset`,
`measure_spans`): any of them changes the file’s digest, which is a miss.

The record lives in a sidecar, `alignment-cache.json`, not in `alignments.json`: that
file is a bare list that every reader parses, so the sidecar keeps it byte-identical. A
missing or unreadable sidecar is a miss, never an error (an old project is recomputed once).

Clip digests are cached by `(size, mtime_ns)` per path in the same sidecar, so a large
clip is not re-read on every call.

### Module Attributes

| [`CACHE_VERSION`](#muvid.footage.align_cache.CACHE_VERSION)   | Bump when the aligner's output changes for the same inputs without any tunable moving.   |
|------------------------------------------------------------------|------------------------------------------------------------------------------------------|

### Functions

| [`alignments_digest`](#muvid.footage.align_cache.alignments_digest)(root)                    | Digest of `alignments.json` as it is now (`""` if there is none).                   |
|---------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------|
| [`file_digests`](#muvid.footage.align_cache.file_digests)(root, paths, \*[, hash_file]) | `{clip_id: sha256}` for `paths`, re-reading a file only if its size or mtime moved. |
| [`is_hit`](#muvid.footage.align_cache.is_hit)(root, key)                          | Does the last recorded run have this `key` and still own `alignments.json`?         |
| [`params_hash`](#muvid.footage.align_cache.params_hash)(params)                        | Stable digest of the aligner's tunables (a changed threshold is a miss).            |
| [`record_run`](#muvid.footage.align_cache.record_run)(root, key)                      | Record that `alignments.json` (as it is now) was computed under `key`.              |
| [`run_key`](#muvid.footage.align_cache.run_key)(song_hash, clip_digests, params)   | The key of an alignment run: song, `{clip_id: content hash}`, tunables.             |

### muvid.footage.align_cache.CACHE_VERSION *= 1*

Bump when the aligner’s output changes for the same inputs without any tunable moving.

### muvid.footage.align_cache.alignments_digest(root)

Digest of `alignments.json` as it is now (`""` if there is none).

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.footage.align_cache.file_digests(root, paths, \*, hash_file=<function \_digest_of_file>)

`{clip_id: sha256}` for `paths`, re-reading a file only if its size or mtime moved.

The remembered digests are saved back to the sidecar (keeping the rest of it).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.align_cache.is_hit(root, key)

Does the last recorded run have this `key` and still own `alignments.json`?

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### muvid.footage.align_cache.params_hash(params)

Stable digest of the aligner’s tunables (a changed threshold is a miss).

```pycon
>>> params_hash({"a": 1}) == params_hash({"a": 1}) != params_hash({"a": 2})
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.footage.align_cache.record_run(root, key)

Record that `alignments.json` (as it is now) was computed under `key`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.align_cache.run_key(song_hash, clip_digests, params)

The key of an alignment run: song, `{clip_id: content hash}`, tunables.

```pycon
>>> k = run_key("s", {"a": "1", "b": "2"}, {})
>>> k == run_key("s", {"b": "2", "a": "1"}, {})
True
>>> k != run_key("s", {"a": "1", "b": "3"}, {})
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)
