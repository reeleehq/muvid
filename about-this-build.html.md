# About this build

This documentation was built on **2026-12-16 21:23 UTC** from commit b3fdffd on branch main, for **muvid 0.0.257** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.257) is ahead of the latest release on PyPI (0.0.256): these docs describe unreleased code.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | b3fdffde6610a1f7a0215b8b519b2d6c39a52bcf |
| Branch              | main                                     |
| Tags at this commit | 0.0.257                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 49905691393                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 0fa164651eeab4b47a2764a1e571ad3c23666360 (in the history of the built commit) |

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

Latest release: 0.0.256, older than the documented version (0.0.257).

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout b3fdffde6610a1f7a0215b8b519b2d6c39a52bcf
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
