# FinAgent

[简体中文](README.zh-CN.md) · [Offline demo](docs/demo.html) · [System design](docs/SYSTEM.md) · [Evaluation](docs/architecture/phase-5/README.md)

FinAgent answers annual financial questions about Chinese A-share companies and generates five-part research reports. It keeps a record of the fiscal period, source fields and calculations behind supported figures. The dashboard and live research prompts are in Chinese. The offline demo supports English and Chinese.

**Can operating cash flow cover profit?** For Kweichow Moutai (600519), the frozen 2024 figures give ¥92.46 billion in operating cash flow divided by ¥86.23 billion in profit attributable to owners, or **1.07×**. The same calculation gives **0.89×** for 2023. Neither result establishes future earnings quality. [Annual report, page 5](https://static.cninfo.com.cn/finalpage/2025-04-03/1222993920.PDF#page=5) · [Input rows](evals/annual.csv)

## Try it without an API key

Download the source and open [docs/demo.html](docs/demo.html) locally in a browser. Choose a company and year, switch languages and inspect why the year-end P/E is withheld. The page contains six frozen snapshots. Only clicking an external citation needs a network connection.

To regenerate the demo and recompute the experiments, use Python 3.12 and uv from the repository root. The first dependency installation needs network access.

```sh
uv sync --locked --python 3.12
uv run --locked python -m evals.demo
uv run --locked python -m evals.phase5
```

## Run the account dashboard

Requires Docker with Compose v2 and Python 3.12. Run the following once in a new checkout. Fill **both** API key fields in the new .env file before starting. The example uses DeepSeek for both roles. Questions and financial context may be sent to the configured provider and incur charges.

```sh
cp -n .env.example .env
python3 deploy/configure.py
```

After configuring .env, build the shared application image, run migrations and create a user.

```sh
docker compose --env-file .compose.env --env-file .env build migrate
docker compose --env-file .compose.env --env-file .env up -d --no-build web worker
docker compose --env-file .compose.env --env-file .env ps -a
docker compose --env-file .compose.env --env-file .env exec web python -m src.storage.accounts alice
```

Open [127.0.0.1:8899](http://127.0.0.1:8899) using that exact host. Select 600519 and 2024. Try **营收同比增长率是多少？** for a local lookup, **经营现金流能否覆盖归母净利润？** for a planned question, or leave the question empty for the full report. Live source coverage varies. Inspect Markdown and JSON for evidence and omissions.

Keep .compose.env with the initialized database. To stop without removing data, run `docker compose --env-file .compose.env --env-file .env down`. See [deployment and recovery](docs/architecture/phase-1.7/README.md) for operations. The default deployment binds to loopback on one host.

[Local CLI, batch and PDF usage](docs/SYSTEM.md#本地命令行)

## How a request runs

```mermaid
flowchart LR
    UI[Dashboard] --> API[FastAPI]
    API <-->|tasks and events| DB[(PostgreSQL)]
    W[Worker] <-->|claim and publish| DB
    W --> D[Fetch and verify fiscal period]
    D --> P{Research intent}
    P -->|Simple query| E[Evidence lookup]
    P -->|Compound query| M[Bounded model plan]
    M --> E
    P -->|Full report| G[Five dimensions and synthesis]
    G --> V[Claim review]
    V --> W
    E --> W
```

The API scopes data to authenticated users. Workers use short database transactions, leases and conditional writes. A worker lost after execution starts does not trigger automatic replay of the full analysis. A model charge can still occur without a saved result. [Architecture decisions](docs/adr/README.md) · [Failure handling](docs/SYSTEM.md)

## FinAgent-Bench

[60 annual questions](evals/questions.json) · [20 additional prompts](evals/phase5_cases.json) · [Protocol](docs/architecture/phase-5/README.md) · [Per-question scores](docs/architecture/phase-5/scores.json)

The benchmark uses annual snapshots for Kweichow Moutai, Midea and BYD from 2023 and 2024, plus 20 routing probes for Gree. These are development samples. Each planner gets at most one model call per question, followed by at most six local tool steps. A routing match requires the expected mode and ordered goals, including expected refusals.

| Planning strategy | Intent matches / 80 | Model calls | Known tokens |
|---|---:|---:|---:|
| Rules only | 51 | 0 | 0 |
| Model with scope checks | 79 | 78 | 29,128 |
| Hybrid, paired replay | 79 | 50 | 19,862 |
| Hybrid, independent run | 80 | 50 | 21,972 |

Hybrid routing avoided **28 of 78 calls**. With identical model outputs, intent matches held steady. In the independent run, token use fell **24.6%**. One fallback decision varied between runs.

| Evaluation | Observed result |
|---|---|
| Answer quality on the original 60 | 36 passed value or direction and source checks, 6 lacked evidence, 18 were outside scope |
| Planning latency on the same 20 extra prompts | Median 862 → 818 ms, P95 1,530 → 1,409 ms. Excludes queueing, fetching and execution |
| [Six full reports](docs/architecture/phase-4.6/scores.json) | 55 calls, 155,965 tokens, median 17.82 s per report. Both workflows passed 20/20 comparable numeric questions |
| Evidence corruption | All 24 injected faults blocked the affected profit and cash coverage figures |
| [Offline regression](evals/baseline.py) | 45/45 passed across nine scenarios repeated five times, including timeouts, invalid JSON and future data |

### Token usage

| Workload | Input | Output | Total | Mean per question or report |
|---|---:|---:|---:|---:|
| Original planning, 80 questions | 21,937 | 7,191 | 29,128 | 364.10 |
| Hybrid planning, 80 questions | 14,146 | 7,826 | 21,972 | 274.65 |
| Six full reports | 107,542 | 48,423 | 155,965 | 25,994.17 |

Planning averages include locally handled questions and exclude downstream report generation. The full reports are a separate workload. Their input includes 86,272 cached tokens, counted once. Planner logs lack a cache breakdown. Reasoning tokens are included in output.

Recompute the [usage breakdown](docs/architecture/usage.json) and benchmark offline after installing dependencies.

```sh
uv run --locked python -m evals.phase5
uv run --locked python -m evals.token_usage
```

## Verify a checkout

```sh
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m playwright install chromium --only-shell
PATH="$PWD/.venv/bin:$PATH" sh deploy/ci.sh
docker build -t finagent:local .
python3 deploy/smoke.py
```

The smoke test uses a disposable Compose project, synthetic market data and scripted model responses. [CI workflow](.github/workflows/ci.yml) · [Test protocol](evals/README.md)

Financial research only. Historical snapshots may include later restatements. Publication times are unverified, qualitative conclusions require review, and the system does not execute trades.

## License

[MIT](LICENSE). Third-party data and linked filings remain subject to their respective terms.
