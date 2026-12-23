# About this build

This documentation was built on **2026-12-23 21:22 UTC** from commit d676b4f on branch main, for **muvid 0.0.266** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | d676b4fa221de24b86cb343bbf84ff5897f7f368 |
| Branch              | main                                     |
| Tags at this commit | 0.0.266                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 51438984133                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 7b3208c02863b25e9899a94070af1f9d95985615 (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.32  |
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

Latest release: 0.0.266, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout d676b4fa221de24b86cb343bbf84ff5897f7f368
pip install "epythet==0.2.32"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
