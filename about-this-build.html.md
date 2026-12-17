# About this build

This documentation was built on **2026-12-17 17:19 UTC** from commit bbf89eb on branch main, for **muvid 0.0.260** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | bbf89eb52e12f0b5ce02fe74c72b909741c966e4 |
| Branch              | main                                     |
| Tags at this commit | 0.0.260                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 50108715097                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | aa437499a8eccf98e1add68f7e626b637c61323b (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.26  |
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

Latest release: 0.0.260, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout bbf89eb52e12f0b5ce02fe74c72b909741c966e4
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
