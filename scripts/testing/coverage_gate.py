"""Run pytest with independent line and branch coverage floors per source directory."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check_coverage_installed() -> bool:
    if importlib.util.find_spec("coverage") is not None:
        return True
    print(
        "缺少 coverage，请在 cablab 环境安装 backend/requirements.txt。",
        file=sys.stderr,
    )
    return False


def run_coverage(
    pytest_args: list[str],
    *,
    thresholds: dict[str, tuple[float, float]],
    env: dict[str, str] | None = None,
    report_path: Path | None = None,
    concurrency: tuple[str, ...] = (),
) -> int:
    if not check_coverage_installed():
        return 1
    test_env = dict(os.environ if env is None else env)
    test_env.pop("PYTEST_ADDOPTS", None)
    test_env.pop("COVERAGE_PROCESS_START", None)

    with TemporaryDirectory(prefix="cablab-coverage-") as directory:
        work = Path(directory)
        config = work / ".coveragerc"
        settings = "[run]\n"
        if concurrency:
            settings += f"concurrency = {','.join(concurrency)}\n"
        config.write_text(settings, encoding="utf-8")
        test_env["COVERAGE_FILE"] = str(work / ".coverage")
        test_env["COVERAGE_RCFILE"] = str(config)
        command = [sys.executable, "-m", "coverage"]
        tests = subprocess.run(
            [
                *command,
                "run",
                "--branch",
                f"--source={','.join(thresholds)}",
                "-m",
                "pytest",
                *pytest_args,
            ],
            env=test_env,
            check=False,
        )
        report_file = work / "coverage.json"
        report = subprocess.run(
            [*command, "json", "-q", "-o", str(report_file)], env=test_env, check=False
        )
        if report.returncode:
            return tests.returncode or report.returncode
        if report_path is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(report_file, report_path)
            print(f"详细覆盖率报告 {report_path}", flush=True)
        files = json.loads(report_file.read_text(encoding="utf-8"))["files"]
        insufficient = False
        for path, (min_lines, min_branches) in thresholds.items():
            summaries = {
                filename: entry["summary"]
                for filename, entry in files.items()
                if filename.startswith(f"{path}/")
            }
            covered_lines = sum(
                summary["covered_lines"] for summary in summaries.values()
            )
            statements = sum(
                summary["num_statements"] for summary in summaries.values()
            )
            covered_branches = sum(
                summary["covered_branches"] for summary in summaries.values()
            )
            branches = sum(summary["num_branches"] for summary in summaries.values())
            lines_pct = 100 * covered_lines / statements if statements else 0
            branches_pct = 100 * covered_branches / branches if branches else 100
            lines_passed = bool(statements) and lines_pct >= min_lines
            branches_passed = branches_pct >= min_branches
            passed = lines_passed and branches_passed
            insufficient |= not passed
            print(
                f"{path} {'通过' if passed else '未通过'}  "
                f"行 {covered_lines}/{statements} = {lines_pct:.2f}%（门槛 {min_lines:g}%）  "
                f"分支 {covered_branches}/{branches} = {branches_pct:.2f}%（门槛 {min_branches:g}%）",
                flush=True,
            )
            if not passed:
                largest_gaps = sorted(
                    summaries.items(),
                    key=lambda item: (
                        (0 if lines_passed else item[1]["missing_lines"])
                        + (0 if branches_passed else item[1]["missing_branches"])
                    ),
                    reverse=True,
                )[:5]
                for filename, summary in largest_gaps:
                    print(
                        f"  {filename}  未覆盖 {summary['missing_lines']} 行 / {summary['missing_branches']} 分支",
                        flush=True,
                    )
        return tests.returncode or int(insufficient)
