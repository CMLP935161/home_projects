"""gimpcli: batch image processing through headless GIMP."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .runner import GimpNotFound, find_gimp, gimp_version, run_jobs, run_script
from .scheme import OPERATIONS, Job, build_op

IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
    ".xcf", ".psd", ".tga", ".ico", ".ppm", ".pgm", ".pbm", ".pnm", ".exr", ".heic", ".heif",
}
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NO_GIMP = 0, 1, 2, 3


class UsageError(Exception):
    pass


class PipelineAction(argparse.Action):
    """Append (operation, value) to args.pipeline so the order on the command line is kept."""

    def __call__(self, parser, namespace, values, option_string=None):
        pipeline = getattr(namespace, "pipeline", None) or []
        pipeline.append((self.dest, values))
        namespace.pipeline = pipeline


def add_operation_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("operations (applied in the order given)")
    for name, (metavar, _b, help_) in OPERATIONS.items():
        kw = dict(dest=name, action=PipelineAction, help=help_)
        if metavar is None:
            kw["nargs"] = 0
        else:
            kw["metavar"] = metavar
        g.add_argument(f"--{name}", **kw)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gimpcli",
        description="Batch image processing through headless GIMP (Script-Fu).",
    )
    p.add_argument("--version", action="version", version=f"gimpcli {__version__}")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    p.add_argument("--gimp", metavar="PATH", help="GIMP binary (default: $GIMP_BIN or gimp-console on PATH).")
    p.add_argument("--timeout", type=float, default=None, metavar="SEC",
                   help="Kill GIMP after this many seconds.")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    pr = sub.add_parser("process", help="Apply operations to images and save them.",
                        description="Apply operations, in order, to one or more images.")
    pr.add_argument("inputs", nargs="+", metavar="INPUT", help="Image files or directories.")
    pr.add_argument("-o", "--output", required=True, metavar="OUT",
                    help="Output file (one input), directory, or template using "
                         "{stem} {name} {ext} {dir}, e.g. 'out/{stem}_small.jpg'.")
    pr.add_argument("-f", "--format", metavar="EXT",
                    help="Output extension when OUT is a directory (default: keep input's).")
    pr.add_argument("-r", "--recursive", action="store_true", help="Recurse into input directories.")
    pr.add_argument("--overwrite", action="store_true", help="Replace existing output files.")
    pr.add_argument("--dry-run", action="store_true", help="Show the plan and Script-Fu; run nothing.")
    add_operation_flags(pr)

    inf = sub.add_parser("info", help="Show size, mode, layers and alpha of images.")
    inf.add_argument("inputs", nargs="+", metavar="INPUT")
    inf.add_argument("-r", "--recursive", action="store_true")

    sub.add_parser("ops", help="List the available operations.")

    ev = sub.add_parser("eval", help="Run raw Script-Fu in headless GIMP.")
    ev.add_argument("script", help="Script-Fu expression, or @file.scm to read it from a file.")

    sub.add_parser("doctor", help="Check that GIMP can be found and report its version.")
    return p


# ---------------------------------------------------------------- input / output

def expand_inputs(items: list[str], recursive: bool) -> list[Path]:
    files: list[Path] = []
    for item in items:
        path = Path(item)
        if path.is_dir():
            it = path.rglob("*") if recursive else path.iterdir()
            files += sorted(f for f in it if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
        elif path.is_file():
            files.append(path)
        else:
            raise UsageError(f"input not found: {item}")
    if not files:
        raise UsageError("no image files found in the inputs")
    seen, unique = set(), []
    for f in files:
        key = f.resolve()
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def plan_outputs(inputs: list[Path], output: str, fmt: str | None) -> list[Path]:
    fmt = fmt.lstrip(".").lower() if fmt else None
    is_template = "{" in output
    out = Path(output)
    as_dir = output.endswith(os.sep) or out.is_dir() or (len(inputs) > 1 and not is_template)
    if (len(inputs) > 1 and not is_template and not out.is_dir()
            and out.suffix.lower() in IMAGE_EXTS):
        raise UsageError(f"{len(inputs)} inputs but OUT looks like one file ({output}); "
                         "give a directory or a template with {stem}")
    if not is_template and not as_dir and fmt:
        raise UsageError("--format applies only when OUT is a directory or template")

    dests = []
    for src in inputs:
        ext = fmt or src.suffix.lstrip(".").lower()
        if is_template:
            try:
                d = Path(output.format(stem=src.stem, name=src.name, ext=ext, dir=str(src.parent)))
            except (KeyError, IndexError, ValueError) as e:
                raise UsageError(f"bad output template {output!r}: {e}") from None
        elif as_dir:
            d = out / f"{src.stem}.{ext}"
        else:
            d = out
        if not d.suffix:
            raise UsageError(f"output {d} has no file extension, so the format is unknown")
        dests.append(d)

    resolved = [d.resolve() for d in dests]
    if len(set(resolved)) != len(resolved):
        raise UsageError("several inputs map to the same output file; use a template with {stem}")
    for src, d in zip(inputs, dests):
        if src.resolve() == d.resolve():
            raise UsageError(f"output would overwrite its input: {d}")
    return dests


# ---------------------------------------------------------------- commands

def cmd_process(args, gimp: str | None) -> tuple[int, dict]:
    pipeline = getattr(args, "pipeline", None) or []
    try:
        ops = [build_op(name, value if isinstance(value, str) else None) for name, value in pipeline]
    except ValueError as e:
        raise UsageError(str(e)) from None
    inputs = expand_inputs(args.inputs, args.recursive)
    outputs = plan_outputs(inputs, args.output, args.format)

    if not args.overwrite:
        exists = [str(d) for d in outputs if d.exists()]
        if exists:
            raise UsageError(f"output exists (use --overwrite): {exists[0]}"
                             + (f" and {len(exists) - 1} more" if len(exists) > 1 else ""))

    jobs = [Job(i, str(s.resolve()), str(d.resolve()), ops) for i, (s, d) in enumerate(zip(inputs, outputs))]
    pipe_desc = [{"op": o.name, "arg": o.arg} for o in ops]

    if args.dry_run:
        from .scheme import job_block
        return EXIT_OK, {
            "dry_run": True,
            "pipeline": pipe_desc,
            "jobs": [{"input": j.src, "output": j.dst} for j in jobs],
            "script_fu": [job_block(j, f"<status-{j.index}>").strip() for j in jobs],
        }

    for d in outputs:
        d.parent.mkdir(parents=True, exist_ok=True)
    binary = find_gimp(gimp)
    res = run_jobs(binary, jobs, timeout=args.timeout)
    failed = sum(not r["ok"] for r in res.results)
    payload = {"pipeline": pipe_desc, "processed": len(jobs) - failed, "failed": failed,
               "results": res.results}
    if failed and os.environ.get("GIMPCLI_DEBUG"):
        payload["gimp_log"] = res.log
    return (EXIT_FAILED if failed else EXIT_OK), payload


def cmd_info(args, gimp: str | None) -> tuple[int, dict]:
    inputs = expand_inputs(args.inputs, args.recursive)
    binary = find_gimp(gimp)
    jobs = [Job(i, str(s.resolve()), None) for i, s in enumerate(inputs)]
    res = run_jobs(binary, jobs, timeout=args.timeout)
    for r in res.results:
        r.pop("output", None)
        r.pop("input_size", None)
    failed = sum(not r["ok"] for r in res.results)
    return (EXIT_FAILED if failed else EXIT_OK), {"images": res.results, "failed": failed}


def cmd_ops(_args, _gimp) -> tuple[int, dict]:
    return EXIT_OK, {"operations": [
        {"name": n, "arg": m, "help": h} for n, (m, _b, h) in OPERATIONS.items()
    ]}


def cmd_eval(args, gimp: str | None) -> tuple[int, dict]:
    script = args.script
    if script.startswith("@"):
        script = Path(script[1:]).read_text(encoding="utf-8")
    binary = find_gimp(gimp)
    proc = run_script(binary, [script], timeout=args.timeout)
    log = (proc.stdout + proc.stderr).strip()
    ok = "batch command executed successfully" in log and "execution error" not in log
    return (EXIT_OK if ok else EXIT_FAILED), {"ok": ok, "log": log}


def cmd_doctor(_args, gimp: str | None) -> tuple[int, dict]:
    binary = find_gimp(gimp)
    version = gimp_version(binary)
    info = {"gimp": binary, "version": version}
    if "version 2." not in version:
        info["warning"] = "gimpcli targets GIMP 2.10; other versions use different Script-Fu names."
    return EXIT_OK, info


COMMANDS = {"process": cmd_process, "info": cmd_info, "ops": cmd_ops,
            "eval": cmd_eval, "doctor": cmd_doctor}


# ---------------------------------------------------------------- output

def print_human(command: str, code: int, data: dict) -> None:
    if command == "ops":
        width = max(len(o["name"]) + len(o["arg"] or "") for o in data["operations"]) + 4
        for o in data["operations"]:
            flag = f"--{o['name']}" + (f" {o['arg']}" if o["arg"] else "")
            print(f"  {flag:<{width}} {o['help']}")
    elif command == "process" and data.get("dry_run"):
        print("pipeline:", " -> ".join(f"{p['op']}({p['arg'] or ''})" for p in data["pipeline"]) or "(none)")
        for j in data["jobs"]:
            print(f"  {j['input']} -> {j['output']}")
        print("\n;; Script-Fu for the first file\n" + data["script_fu"][0])
    elif command == "process":
        for r in data["results"]:
            if r["ok"]:
                print(f"ok    {r['input']} -> {r['output']}  "
                      f"{r['input_size'][0]}x{r['input_size'][1]} -> {r['width']}x{r['height']}")
            else:
                print(f"FAIL  {r['input']}: {r['error']}", file=sys.stderr)
        print(f"{data['processed']} processed, {data['failed']} failed")
    elif command == "info":
        for r in data["images"]:
            if r["ok"]:
                print(f"{r['input']}: {r['width']}x{r['height']} {r['mode']}, "
                      f"{r['layers']} layer(s), alpha={'yes' if r['alpha'] else 'no'}")
            else:
                print(f"{r['input']}: FAIL {r['error']}", file=sys.stderr)
    elif command == "eval":
        print(data["log"])
    else:
        for k, v in data.items():
            print(f"{k}: {v}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code, data = COMMANDS[args.command](args, args.gimp)
    except UsageError as e:
        code, data = EXIT_USAGE, {"error": str(e)}
    except GimpNotFound as e:
        code, data = EXIT_NO_GIMP, {"error": str(e)}
    except __import__("subprocess").TimeoutExpired:
        code, data = EXIT_FAILED, {"error": f"GIMP did not finish within {args.timeout}s"}

    if args.json:
        json.dump({"ok": code == EXIT_OK, **data}, sys.stdout, indent=2)
        print()
    elif "error" in data and len(data) == 1:
        print(f"gimpcli: {data['error']}", file=sys.stderr)
    else:
        print_human(args.command, code, data)
    return code


if __name__ == "__main__":
    sys.exit(main())
