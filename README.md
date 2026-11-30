# Settlement & Reconciliation Engine

When a business accepts card or transfer payments, four systems keep their own records of the
same money: the payment provider, the merchant's own system, the provider's settlement reports
and the bank statement. These records often disagree.

This project imports all four, matches them with deterministic rules, and flags every
discrepancy with the exact records behind it. People then work through each discrepancy in an
audited workflow. An optional AI assistant helps explain a discrepancy, but it never does
arithmetic and never decides whether records match.

![Dashboard](docs/images/dashboard.png)

## Architecture

```mermaid
flowchart LR
    subgraph Sources
      P[provider.csv]
      M[merchant.csv]
      S[settlement.csv]
      B[bank.csv]
    end
    UI[React + TypeScript UI] -->|HTTP| API
    Sources -->|upload| API[FastAPI]
    API --> DB[(PostgreSQL)]
    API -->|queue run| R[(Redis)]
    R --> W[Celery worker]
    W --> E[Reconciliation engine]
    E --> DB
    API --> AG[Investigation assistant]
    AG -->|read-only| DB
```

See [docs/TESTING.md](docs/TESTING.md) to run it

Licensed under [MIT](LICENSE).
