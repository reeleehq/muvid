# About this build

This documentation was built on **2026-12-18 17:53 UTC** from commit ac5246a on branch main, for **muvid 0.0.261** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | ac5246ae64c52bb52372ea3af5915a48d52d314e |
| Branch              | main                                     |
| Tags at this commit | 0.0.261                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 50351551189                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | ed8d7d87e8e6709d494af5bd906f914bfe9791a1 (in the history of the built commit) |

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

Latest release: 0.0.261, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout ac5246ae64c52bb52372ea3af5915a48d52d314e
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
