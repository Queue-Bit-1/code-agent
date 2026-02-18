#!/usr/bin/env python3
"""
Code Agent — Domain-Adaptive Agentic Code Execution

Usage:
    code-agent "your task here"
    code-agent --config config.yaml "your task"
    code-agent -v "your task"
"""
import argparse
import logging
import os
import sys
import warnings

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_TELEMETRY", "False")
warnings.filterwarnings("ignore")

__version__ = "0.1.0"


def main():
    parser = argparse.ArgumentParser(description="Code Agent")
    parser.add_argument("task", nargs="*", help="Task to execute")
    parser.add_argument("--config", type=str, help="Config file path")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"code-agent {__version__}")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level, format="%(levelname)s - %(message)s",
        stream=sys.stdout,
    )

    if not args.quiet:
        print(f"""
╔═══════════════════════════════════════════════════╗
║  Code Agent {__version__} — Domain-Adaptive Code Execution  ║
╚═══════════════════════════════════════════════════╝
""")

    from agent.core.config import Config
    config = Config.load(args.config)
    if args.verbose:
        config.verbose = True

    if not args.task:
        parser.print_help()
        return

    task = " ".join(args.task)
    _run(task, config)


def _run(task: str, config):
    from agent.orchestrator.workflow import Orchestrator

    logger = logging.getLogger("agent")
    logger.info(f"Task: {task}")

    orch = Orchestrator(config)
    ws = orch.run(task)

    if ws.success:
        n_done = len(ws.completed)
        n_total = len(ws.execution_order)
        total_iter = sum(ss.attempts for ss in ws.subtask_states.values())
        print(f"\n✓ Task completed  ({n_done}/{n_total} subtasks, {total_iter} iterations)")
        if ws.state:
            print(f"  State keys: {list(ws.state.keys())[:10]}")
    else:
        print(f"\n✗ Task failed  (phase={ws.phase.value})")
        if ws.current:
            ss = ws.subtask_states.get(ws.current)
            if ss and ss.errors:
                print(f"  Last error: {ss.errors[-1][:200]}")


if __name__ == "__main__":
    main()
