# About this build

This documentation was built on **2026-12-29 03:03 UTC** from commit df05e33 on branch main, for **muvid 0.0.272** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | df05e3348b43727f6117dbdd6ea538297e2a0320 |
| Branch              | main                                     |
| Tags at this commit | 0.0.272                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 52435361289                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 2a207d7c4138e18cc7f421cea6d168bd746e11a9 (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.36  |
| Sphinx   | 9.1.1   |
| docutils | 0.22.4  |
| Python   | 3.12.16 |

## Configuration as resolved

|               |                                         |
|---------------|-----------------------------------------|
| theme         | auto (Sphinx theme sphinxawesome_theme) |
| accent        | #0e6a27                                 |
| api_generator | autosummary                             |
| ignore        | tests/, scrap/, examples/               |
| agent_outputs | true                                    |
| aggregates    | md                                      |
| ai_artifacts  | true                                    |

## Package on PyPI

Latest release: 0.0.272, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout df05e3348b43727f6117dbdd6ea538297e2a0320
pip install "epythet==0.2.36"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
