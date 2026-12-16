# muvid.footage.alignment_graph

The alignments of a project as one queryable thing (muvid#17 item 2).

`load_alignments()` returns a list, and every consumer used to build its own
`{clip_id: alignment}` index from it and loop over it to ask “who covers song time t?”.
[`AlignmentGraph`](#muvid.footage.alignment_graph.AlignmentGraph) is that index, once: a read-only `Mapping` of `clip_id` to
[`FootageAlignment`](muvid.footage.edl.html.md#muvid.footage.edl.FootageAlignment), plus the three questions asked of it
(`covering`, `coverage`, spans).

A *span* is a stretch of one clip measured at its own offset
([`MeasuredSpan`](muvid.footage.edl.html.md#muvid.footage.edl.MeasuredSpan), muvid#16). A span has no id of its own in the
stored record, so it is addressed by `(clip_id, index)`: its position in the clip’s
`spans` tuple, which `measure_spans` writes in clip-time order and replaces wholesale.
That key is valid for as long as the alignment it was read from; it is not a durable id.

Pure: no I/O, so it needs neither the workspace nor numpy.

### Classes

| [`AlignmentGraph`](#muvid.footage.alignment_graph.AlignmentGraph)(alignments, \*[, song_duration])   | `{clip_id: FootageAlignment}` with the coverage questions asked of it.   |
|----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------|

### *class* muvid.footage.alignment_graph.AlignmentGraph(alignments, `*`, song_duration=None)

Bases: [`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)

`{clip_id: FootageAlignment}` with the coverage questions asked of it.

```pycon
>>> from muvid.footage.edl import FootageAlignment as A
>>> g = AlignmentGraph([A('a', 0.0, 0.9, 6.0, (0.0, 6.0)),
...                     A('b', 4.0, 0.9, 6.0, (4.0, 10.0))], song_duration=12.0)
>>> sorted(g), g['a'].offset_s
(['a', 'b'], 0.0)
>>> [a.clip_id for a in g.covering(5.0)], g.covering(11.0)
(['a', 'b'], [])
>>> g.coverage()['gaps']
[SongInterval(start=10.0, end=12.0)]
```

#### *property* by_clip *: [Mapping](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [FootageAlignment](muvid.footage.edl.html.md#muvid.footage.edl.FootageAlignment)]*

The index itself, read-only (the dict consumers used to build by hand).

#### coverage()

The song’s covered intervals and the gaps between them, both in song time.

`covered` is the union of every overlapping clip’s coverage, `gaps` what
remains of `[0, song_duration]`, and together they tile it exactly:
`sum(durations of both) == song_duration`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### covering(song_t)

The alignments whose coverage holds song time `song_t` (overlaps shown).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`FootageAlignment`](muvid.footage.edl.html.md#muvid.footage.edl.FootageAlignment)]

#### song_duration

needed by [`coverage()`](#muvid.footage.alignment_graph.AlignmentGraph.coverage) only; a graph read as an index needs no song

#### span(key)

The span at `key`; `KeyError` when there is none.

* **Return type:**
  [`MeasuredSpan`](muvid.footage.edl.html.md#muvid.footage.edl.MeasuredSpan)

#### spans()

Every measured span, keyed `(clip_id, index)` (see the module docstring).

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Iterator)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`int`](https://docs.python.org/3/builtins/functions.html#int)], [`MeasuredSpan`](muvid.footage.edl.html.md#muvid.footage.edl.MeasuredSpan)]]
