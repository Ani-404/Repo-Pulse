# RepoPulse

Find open-source work and estimate whether a project team will reply to an external pull request within seven days.

## Run locally

```sh
docker compose -p repopulse-verify up --build -d
```

Open [RepoPulse](http://localhost:8000) or the [API docs](http://localhost:8000/docs). Stop with `docker compose -p repopulse-verify down`.

The bundled examples work offline. For full live history, set `GITHUB_TOKEN` in a local `.env` using [.env.example](.env.example) and a [read-only public GitHub token](https://github.com/settings/personal-access-tokens/new). Restart the app after changes. Without a token, REST lookups cover up to 100 PRs and 12 external timelines.

- **Discover** searches unassigned issues. Paste a URL or select **Worth contributing?** to see recent activity, merge rates and team responses. The verdict uses the newest 30 PRs, up to five external discussions and first-PR checks for up to three authors.
- **Compare** accepts two or three repositories. Try `fastapi/fastapi` and `psf/black`. Expand **Why this estimate?** to see which inputs raised or lowered the prediction.

Both tabs share the same model and six-hour estimate cache. A reply can include a request for changes. Merge rates are separate. Live forecasts require five known outcomes and at least 80% coverage among external PRs whose seven-day window has ended. If the history is incomplete or takes over 60 seconds, the app explains why a forecast is unavailable. Only the dated example uses historical replays.

## Model and evidence

[Backend](backend/) serves numeric trees in pure Python. The calibrated gradient boosting model uses 90 days of prior PR activity, including reply rates, review backlog, responder workload and merge history. Tree Shapley values explain the estimate. The 95% interval describes observed replies only.

The [original evaluation](artifacts/evaluation.json) used 61,454 training PRs opened before March 25, 2025. The April 1 to May 24 holdout included 3,745 PRs from 82 projects with separate owners.

| Historical result | Mean Brier per project (lower is better) | ROC-AUC |
| --- | ---: | ---: |
| Smoothed history | 0.1610 | 0.8084 |
| Calibrated boosting | 0.1542 | 0.8142 |

The archive favors active projects and can miss comments or misclassify roles. These results describe the historical test period. Live collection uses GitHub GraphQL and reported author associations.

## Development

Use Python 3.11+ in a virtual environment. Stop the Docker preview first if port 8000 is occupied.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m uvicorn app:app --reload
```

## Training and deployment

For offline ML work use Python 3.14 and `python -m pip install -r requirements-ml.txt`. Run commands from the project root.

- `python -m ml.dataset` builds the historical CSVs from the public ClickHouse archive. Explore them in [eda.ipynb](ml/eda.ipynb) with Matplotlib and ipykernel.
- `python -m ml.train` rebuilds the original model, overwriting local artifacts and demo predictions.
- `python -m ml.refresh --output candidate/new` evaluates a fresh candidate using the [96-project roster](ml/repos.csv) and a token. Choose an unused output directory. Interrupted runs reuse same-day checkpoints. Add `--reuse-data` to reuse a fresh complete CSV.

[Monthly retraining](.github/workflows/model.yml) uses the Actions token or `REPOPULSE_GITHUB_TOKEN`. Both 60-day holdouts must beat the active model and smoothed history on mean project Brier score without increasing per-PR error against the active model. Review passing JSON files before promoting them under `artifacts/`.

[CI](.github/workflows/ci.yml) checks tests, JavaScript and model replacements. Pushes to main deploy to AWS ECS Fargate with configured credentials. For authenticated lookups set `REPOPULSE_GITHUB_TOKEN_ARN` to a secret ARN readable by the ECS execution role. Keep tokens out of Git. The API logs prediction distribution shifts every 100 live predictions.
