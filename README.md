# autoinfra — Cyber Range Platform

Vendor-neutral cyber range orchestration platform: canonical topology model, durable
provisioning workflow, governed test-case catalog, traffic/adversary-emulation adapters,
VPN access, and evidence/scoring for repeatable POCs.

This repository implements the **mock-provider MVP** of
[docs/plan/implementation-plan.md](docs/plan/implementation-plan.md). No real
infrastructure is touched: every provider, generator, VPN, and device sits behind an
adapter with a simulated backend.

- Project memory and conventions: [CLAUDE.md](CLAUDE.md)
- Delivery process (worker → reviewer → orchestrator): [docs/process.md](docs/process.md)
- Task backlog and status: [docs/tasks/BACKLOG.md](docs/tasks/BACKLOG.md)

```bash
pip install -e ".[dev]"
```

```bash
pytest && ruff check . && ruff format --check .
```
