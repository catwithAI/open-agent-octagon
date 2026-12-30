# octagon-contracts

Zero-business-dependency source of truth for the three Octagon v1 wire
contracts:

* `RunSpec` — `octagon-run-spec-v1` (product → execution kernel)
* `EvidenceBundle` — `octagon-evidence-bundle-v1` (execution kernel → verdict kernel)
* `Verdict` — `octagon-verdict-v1` (verdict kernel → all products)

The package depends only on `pydantic>=2`. `kernel/`, `release-gate/`,
`skill-studio/`, and `app-audit/` consume it as a local path dependency so the
models, enums and schema-version constants stay in sync across the monorepo.

See [`docs/contracts/`](../docs/contracts/README.md) for the HTTP consumer guide
and architecture specs.

```python
from octagon_contracts import Verdict, VERDICT_SCHEMA_VERSION
```

Golden JSON fixtures live in `tests/fixtures/` and are validated by
`tests/test_contracts_golden.py`.

```bash
cd contracts && uv run --with pytest pytest -q
```