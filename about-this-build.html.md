# About this build

This documentation was built on **2026-12-23 21:40 UTC** from commit c29b648 on branch main, for **muvid 0.0.267** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.267) is ahead of the latest release on PyPI (0.0.266): these docs describe unreleased code.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | c29b6488aeeed9c1e8153cdead53296140d9b235 |
| Branch              | main                                     |
| Tags at this commit | 0.0.267                                  |
| Working tree        | clean                                    |
| Remote              | https://github.com/reeleehq/muvid        |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | reeleehq/muvid                                                                |
| Run          | 51441539762                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | c76015d0880e764bf118dcd5763837bacfcdf96f (in the history of the built commit) |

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

Latest release: 0.0.266, older than the documented version (0.0.267).

## Reproduce

```bash
git clone https://github.com/reeleehq/muvid && cd muvid
git checkout c29b6488aeeed9c1e8153cdead53296140d9b235
pip install "epythet==0.2.32"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
