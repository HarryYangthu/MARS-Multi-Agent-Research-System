"""Evaluation command of the toy project: train once and print MARS's result JSON (last line)."""

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--data", required=True)
parser.add_argument("--steps", type=int, default=0)
parser.add_argument("--seed", type=int, default=0)
parser.add_argument("--output", required=True)
parser.add_argument("--data-dir")
parser.add_argument("--overrides", required=True)
args = parser.parse_args()
overrides = json.loads(Path(args.overrides).read_text(encoding="utf-8"))
command = [sys.executable, "train.py", "--data", args.data, "--steps", str(args.steps), "--seed", str(args.seed)]
if "learning_rate" in overrides:
    command += ["--learning-rate", str(overrides["learning_rate"])]
done = subprocess.run(command, capture_output=True, text=True)
if done.returncode:
    print(json.dumps({"ok": False, "error": done.stderr[-1000:]}))
    sys.exit(0)
result = json.loads(done.stdout.strip().splitlines()[-1])
Path(args.output).mkdir(parents=True, exist_ok=True)
Path(args.output, "result.json").write_text(json.dumps(result), encoding="utf-8")
data_dir = Path(args.data_dir) if args.data_dir else Path(args.output) / 'data'
data_dir.mkdir(parents=True, exist_ok=True)
with (data_dir / 'training.csv').open('w', newline='', encoding='utf-8') as handle:
    writer = csv.writer(handle)
    writer.writerow(['step', 'loss'])
    writer.writerows(result['curve'])
(data_dir / 'manifest.json').write_text(
    json.dumps(
        {
            'series': [
                {
                    'name': 'training',
                    'file': 'training.csv',
                    'x': 'step',
                    'y': 'loss',
                    'kind': 'curve',
                    'unit': {'x': 'step', 'y': ''},
                    'label': 'Training',
                }
            ]
        }
    ),
    encoding='utf-8',
)
print(
    json.dumps(
        {
            "ok": True,
            "metrics": {"val_mse": result["val_mse"], "params": result["params"]},
            "curve": result["curve"],
            "completed_steps": args.steps or 2000,
            "training_steps": args.steps or 2000,
        }
    )
)
