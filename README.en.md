# MARS

[中文](README.md)

MARS is a project-based autonomous research workbench. It turns goals, constraints and budgets into literature research, proposals, candidate code changes, measured evaluations, comparisons and reusable insights. Each project supplies its own code, data and evaluation protocol.

## Components

| Directory | Contents |
| --- | --- |
| `mars-core` | Research engine, `mars` CLI, model access, durable jobs and experiment store |
| `mars-app` | FastAPI service and React workbench, kernel API version 8 |
| `mars-deploy` | Windows x64 / Linux offline installation, checks and update packages |
| `bench` | Single coding agent, complete MARS and context-assembler ablation |

## Local setup

Install Python 3.11+ and Git, then use one environment for both packages. The repository includes built frontend assets.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e './mars-core[dev]' -e ./mars-app
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8020
```

Open `http://127.0.0.1:8020`. Windows source installations use `.venv\Scripts\python.exe`. Offline installations have dedicated launchers.

Configure models in Settings or copy `mars-core/configs/models.example.yaml` to a local file and set `MARS_MODELS_CONFIG`. Credentials come from environment variables or local env files. `stream: auto` uses the capability profile and retries an alternative transport once after a protocol error. The retry window defaults to 30 minutes. Jobs wait for an unavailable model and resume after it recovers. An optional `judge` role selects the review model.

## Workbench

The six pages are Overview, Research, Experiments, Charts and reports, Materials, and Settings. They expose objective progress, the measured Pareto frontier, candidate lineage, approvals, all experiment sources, raw series, reports, insights, project context and Skill controls. Settings include model connections, raw-data retention and automatic task recovery, which starts disabled.

The bottom command bar returns an editable research contract, a task confirmation, a chart or an answer with experiment references. Evaluation work starts after confirmation. Analysis tasks retain their scripts, images and data. Computed columns appear as `derived.<name>` and support subsequent charts and exports.

Contracts specify objectives with direction, expected and acceptable values, hard constraints, time / evaluation / Token budgets, and an approval mode. A missing acceptable value is drafted at 80% of the baseline-to-expected change. Approval modes are key nodes, stepwise and AI takeover. Users can add notes or proposals, pause families, continue from a candidate, adjust budgets and stop research.

Detached workers preserve completed steps across interruption. Task states are Running, Waiting for model, Awaiting approval, Interrupted and resumable, and Complete. Result levels are Expected, Acceptable and Not reached.

## Run the toy project from a clean checkout

After installing dependencies, run these commands from the repository root with a fresh target directory.

```sh
cp -R mars-core/examples/toy /tmp/mars-toy
git -C /tmp/mars-toy/source init -q
git -C /tmp/mars-toy/source add model.py train.py
git -C /tmp/mars-toy/source -c user.name=Toy -c user.email=toy@localhost commit -qm baseline
.venv/bin/mars --project /tmp/mars-toy project inspect --json
.venv/bin/python -c 'from mars import api; p="/tmp/mars-toy"; b=api.baseline_dir(project_root=p); print(api.evaluate(b,"clean",40,1,baseline=True,details=True,project_root=p))'
```

The measured result includes an experiment id and artifact directory. `runs/evaluations/<id>/data/` contains `training.csv` and `manifest.json`. Open the project in the workbench to inspect results and curves. Autonomous code changes also require model configuration, ZCode and a working system sandbox.

## Command line

```sh
mars --project /path/to/project ask 'Compare the selected experiments' --json
mars --project /path/to/project research start tasks/research.yaml
mars --project /path/to/project research status RUN_ID --json
mars --project /path/to/project research approve RUN_ID --ids P00,P01
mars --project /path/to/project jobs list --json
mars --project /path/to/project jobs resume JOB_ID
mars --project /path/to/project tool list --json
mars --project /path/to/project batch params.json
mars --project /path/to/project plot chart.json --output runs/figures/chart.png
mars --project /path/to/project report report.json --output runs/reports/report.md
mars models check --role strong
mars update /path/to/update.zip --json
mars update --rollback --json
```

Other commands include `project new/list/inspect`, `research note/continue/proposal/pause/budget/mode/stop`, `verify`, `hpo`, `survey`, `import`, and `jobs status/stop`. Commands support `--json` and `--yes`. Legacy command aliases remain available.

## Project extensions

`.mars/project.yaml` uses schema_version 2. `tools` declares commands, parameter schemas, artifacts and compute requirements. Skills live in `.mars/skills/<name>/SKILL.md` and can be retrieved automatically or required by a contract. `mcp_servers` declares stdio / HTTP services and environment-variable references. Workers connect at task startup.

The kernel writes immutable measurements to `runs/mars.db` and imports existing history on first access. Derived columns retain script and input provenance separately. Evaluation commands can write raw data and a manifest through `{data_dir}`. Charts, CLI rendering and reports share numerical preparation. Reports support Markdown, Word, PPT and Excel, with optional project docx / pptx templates.

Analysis scripts can read project runs data and Python runtime libraries, and write their own task artifacts. macOS uses sandbox-exec and Linux uses bubblewrap through the deployment wrapper. The current Windows wrapper refuses strict analysis read isolation. Platform-specific checks are documented in the deployment guide.

## Tests and benchmark

```sh
cd mars-core
../.venv/bin/python -m pytest -q
cd ../mars-app
../.venv/bin/python -m pytest -q
cd web
npm ci
npm test
npm run build
```

Run application tests and the frontend build sequentially. Commit the refreshed `web/dist` after frontend changes. From the repository root, validate all benchmark groups with local test substitutes.

```sh
.venv/bin/python bench/run.py --dry-run --out /tmp/mars-benchmark
```

Each group defaults to three repetitions and produces Markdown and JSON summaries with per-trial logs and measured artifacts. Dry runs validate the protocol. Real-model comparisons are launched separately by the user.

[Project interface](mars-core/docs/项目接口.md) · [Benchmark](bench/README.md) · [Offline installation](mars-deploy/docs/install.md) · [Updates](mars-deploy/docs/updates.md) · [Windows checks](mars-deploy/docs/windows.md)

## Onboard an existing repository

Create a project, choose the source repository and open its readiness checklist. Select **Set up with AI**, review the objective, metrics, editable files, domain background, datasets and evaluation adapter, then confirm a small baseline run. The shared activity stream exposes model calls, elapsed time, full inputs and outputs, and completed artifacts. Interrupted setup resumes from the existing task.

The materials page accepts documents, spreadsheets, images and pasted notes. Repository README files and AGENTS.md are discovered automatically and can be excluded. Image-capable model profiles use `supports_images: true`. Other calls receive image names and descriptions.

Dataset management supports multiple file paths, folder patterns, labels, tags and group configuration. Data stays at its original location. Large selections use searchable tag-aware controls. Tasks and research stages accept references such as `datasets: ["tag:batch-a"]`.

The command bar uses the current page and selected research to retrieve process artifacts on demand. Questions about analysis, literature, reviews, decisions, interruptions and budget use those records. Missing stages are identified explicitly.
