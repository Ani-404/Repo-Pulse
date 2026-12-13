# RepoPulse

Find a first contribution, compare open-source projects and check the maintenance activity of the packages you use.

## Run locally

```sh
docker compose -p repopulse-verify up --build -d
```

Open [RepoPulse](http://localhost:8000) or [the API docs](http://localhost:8000/docs). Stop the demo with `docker compose -p repopulse-verify down`.

Each tab opens with a dated example from public GitHub and package metadata. Submit the form for a live lookup. No account, database, model or API key is required. An optional `GITHUB_TOKEN` with public read access increases the available GitHub request budget. The server caches small responses in memory for five minutes.

## Try the demo

| Tab | Try | What you get |
| --- | --- | --- |
| Discover | Search Python for `documentation` or paste `https://github.com/fastapi/fastapi` | Keywords return open issues. A repository URL or `owner/repo` opens the contribution report and matching issues. |
| Compare | Compare `fastapi/fastapi` and `pallets/flask` | Latest pushes, GitHub releases, issue closure counts, licenses and stars. |
| Audit | Paste or select a public `requirements.txt` or `package.json` | Package-to-repository links and activity flags. Use **Find issues** to explore a dependency. |

## Reading the contribution report

Paste a GitHub URL or `owner/repo` in Discover and choose **Analyze repo**. The language filter applies only to broad searches. The report links to contribution guidelines, explains the recommendation and lists unassigned issues. When there are no matching good first issues, it shows other unassigned work. Use the PR links under the calculation notes to check the evidence.

- **Merge rates** use the newest 30 pull requests. Count closed, non-draft PRs from external human authors only. For up to three distinct authors, verify the earliest PR in this repository using GitHub search. Only verified first PRs closed in the sample enter the first-time rate.
- **First team reply** uses the first 100 conversation comments and 100 reviews on up to five external PRs. Open PRs get two days before sampling. Exclude bots and self-replies. The median covers answered PRs only, with response coverage shown separately.
- **Active team members** counts distinct owners, members and collaborators seen submitting sampled PRs or replying in those threads in the last 90 days. This is a lower bound. A dash indicates insufficient evidence. A cold lookup can use up to 13 GitHub core requests and five search requests. Issue lookups run before first-PR verification.

**Limits.** Compare excludes PRs and measures up to 50 issues from the last 100 issue and PR records. Activity flags use archive status and days since the last push. Recent means up to 30 days, Check activity means 31–179 days and Quiet means 180 days or more. A quiet project can still be stable. Audit checks maintenance only, without version or vulnerability analysis.

**Privacy.** Submit public manifests only. The server reads the submitted text and sends up to ten unique direct package names to PyPI or npm. It does not install packages, execute scripts, follow manifest URLs or store the manifest in a database. npm reads only the `dependencies` section. Local and URL requirements are skipped.

## Development

With Python 3.11+ in an activated virtual environment, run the following from the project root. Stop the Docker demo first if port 8000 is occupied.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m uvicorn app:app --reload
```

`app.py` exposes `POST /api/discover`, `POST /api/report`, `POST /api/compare`, `POST /api/audit` and `GET /health`. Example report body is `{"repo":"pallets/flask","label":"good first issue"}`. The async methods on `services.RepoPulse` share one HTTPX client and limit concurrent requests to five.

GitHub Actions runs offline tests and a JavaScript syntax check. The existing deployment job builds the service and deploys it to AWS ECS on a push to main with the configured credentials.
