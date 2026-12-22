# octagon-contracts

Zero-business-dependency source of truth for the three Octagon v1 wire
contracts:

* `RunSpec` — `octagon-run-spec-v1` (product → execution kernel)
* `EvidenceBundle` — `octagon-evidence-bundle-v1` (execution kernel → verdict kernel)
* `Verdict` — `octagon-verdict-v1` (verdict kernel → all products)

The package depends only on `pydantic>=2`. The kernel, `release-gate` and
`skill-studio` consume it as a local path dependency so the models, enums and
schema-version constants can never drift apart again.

```python
from octagon_contracts import Verdict, VERDICT_SCHEMA_VERSION
```

Golden JSON fixtures live in `tests/fixtures/` and are validated by
`tests/test_contracts_golden.py`.

```bash
cd contracts && uv run --with pytest pytest -q
```