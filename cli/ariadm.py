#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AriaDM CLI — one command per job, non-interactive, JSON/NDJSON for agents.

Examples:
    ariadm get <URL> --json
    ariadm info <URL> --ndjson
    ariadm batch -f urls.txt --json -c 2
    ariadm doctor
    ariadm serve --port 8899
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_REAL_FILE = os.path.realpath(__file__)
REPO_ROOT = os.path.dirname(os.path.dirname(_REAL_FILE))
CLI_DIR = os.path.dirname(_REAL_FILE)
for _path in (REPO_ROOT, CLI_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from cli import __version__, compat, daemon_ctl, paths, task_store
from cli.browser_sniffer import find_browser_executable
from cli.engine_router import (
    build_plan,
    find_aria2c,
    find_ffmpeg,
    find_nm3u8dl,
    find_streamlink,
    find_ytdlp,
    run_plan,
)
from cli.hls import Variant, estimate_size, select_variant
from cli.report import (
    AriaDMError,
    ExitCode,
    Reporter,
    completed_file_from_manifest,
    write_job_manifest,
)
from cli.sniffer_engine import ResolveResult, VideoSniffer
from cli.util import format_bytes, job_id

COMMANDS = {"get", "info", "batch", "doctor", "serve", "tasks", "list", "ps"}


# --------------------------------------------------------------------------- args
def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("urls", nargs="*", help="page or media URL(s)")
    parser.add_argument("-f", "--file", help="file with one URL per line ('-' = stdin)")
    parser.add_argument("--jsonl-in", action="store_true", help="read JSONL items from stdin")
    parser.add_argument("-q", "--quality", help="best, 1080p, 720p, <=720 ...")
    parser.add_argument("-d", "--dir", default="~/Downloads", help="download directory")
    parser.add_argument("-o", "--output", help="filename or yt-dlp output template")
    parser.add_argument("-c", "--concurrency", type=int, default=2, help="parallel downloads")
    parser.add_argument("-j", "--connections", type=int, default=16,
                        help="aria2c connections / yt-dlp -N fragments")
    parser.add_argument("--engine", choices=["auto", "ytdlp", "http", "browser"], default="auto")
    parser.add_argument("--no-browser", action="store_true", help="never launch a browser")
    parser.add_argument("--headed", action="store_true", help="start browser headed")
    parser.add_argument("--cdp", help="attach to a running Chromium via CDP URL")
    parser.add_argument("--profile", help="browser profile directory")
    parser.add_argument("--ephemeral", action="store_true", help="do not persist browser state")
    parser.add_argument("--cookies", help="Netscape cookies.txt file")
    parser.add_argument("--cookies-from-browser", help="brave/chrome/firefox (for yt-dlp)")
    parser.add_argument("--click", help="CSS selector to click before waiting for media")
    parser.add_argument("--timeout", type=float, default=30, help="sniff timeout seconds")
    parser.add_argument("--retries", type=int, default=2, help="resolve/download retries")
    parser.add_argument("--resume", dest="resume", action="store_true", default=True)
    parser.add_argument("--no-resume", dest="resume", action="store_false")
    parser.add_argument("--archive", nargs="?", const=str(paths.data_dir() / "archive.txt"),
                        help="yt-dlp download archive file")
    parser.add_argument("--dry-run", action="store_true", help="resolve and print the plan")
    parser.add_argument("--print", dest="print_field", metavar="FIELD",
                        help="print one field, e.g. %%(title)s or file")
    parser.add_argument("--json", action="store_true", help="one JSON object on stdout")
    parser.add_argument("--ndjson", action="store_true", help="one JSON event per line")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--no-cache", action="store_true", help="ignore sniff cache")
    parser.add_argument("--allow-private", action="store_true", help="allow private/loopback URLs")
    parser.add_argument("--proxy", help="proxy URL for browser and downloader")
    parser.add_argument("--yes", action="store_true", help="never prompt")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ariadm",
        description="AriaDM — video sniffer & multi-threaded downloader for agents",
    )
    parser.add_argument("--version", action="version", version=f"ariadm {__version__}")
    sub = parser.add_subparsers(dest="command")

    get = sub.add_parser("get", help="download URL(s)")
    add_common(get)

    info = sub.add_parser("info", help="resolve only, print variants")
    add_common(info)

    batch = sub.add_parser("batch", help="non-interactive batch download")
    add_common(batch)

    doctor = sub.add_parser("doctor", help="check the environment")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--quiet", action="store_true")
    doctor.add_argument("--verbose", action="store_true")

    serve = sub.add_parser("serve", help="local HTTP API on 127.0.0.1:8899")
    serve.add_argument("--port", type=int, default=8899)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--token", help="require X-AriaDM-Token / ?token=")
    serve.add_argument("--engine", choices=["auto", "ytdlp", "http", "browser"], default="auto")
    serve.add_argument("--no-browser", action="store_true")
    serve.add_argument("--allow-private", action="store_true")
    serve.add_argument("--timeout", type=float, default=30)
    serve.add_argument("--verbose", action="store_true")
    serve.add_argument("--quiet", action="store_true")

    tasks_parser = sub.add_parser("tasks", aliases=["list", "ps"], help="list recent and active download tasks")
    tasks_parser.add_argument("--clear", action="store_true", help="clear completed tasks")
    tasks_parser.add_argument("--json", action="store_true", help="output JSON")
    return parser


def normalise_argv(argv: list[str]) -> list[str]:
    if not argv:
        return ["get"]
    if argv[0] in COMMANDS or argv[0] in ("-h", "--help", "--version"):
        return argv
    if "--info" in argv:
        return ["info"] + [arg for arg in argv if arg != "--info"]
    if argv[0].startswith("-"):
        return ["get"] + argv
    return ["get"] + argv


# --------------------------------------------------------------------------- input
def collect_items(args) -> list[dict]:
    items: list[dict] = []
    for url in getattr(args, "urls", []) or []:
        items.append({"url": url.strip()})

    if getattr(args, "jsonl_in", False):
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                raise AriaDMError("USAGE", f"invalid JSONL line: {line[:80]}")
            if isinstance(payload, str):
                payload = {"url": payload}
            if not isinstance(payload, dict) or not payload.get("url"):
                raise AriaDMError("USAGE", "each JSONL item needs a 'url'")
            items.append(payload)

    file_path = getattr(args, "file", None)
    if file_path:
        if file_path == "-":
            stream = sys.stdin
            close = False
        else:
            try:
                stream = open(os.path.expanduser(file_path), "r", encoding="utf-8")
            except OSError as exc:
                raise AriaDMError("USAGE", f"cannot read {file_path}: {exc}")
            close = True
        try:
            for line in stream:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                items.append({"url": line})
        finally:
            if close:
                stream.close()

    if not items:
        if (
            sys.stdin.isatty()
            and getattr(args, "command", "") in ("get", "batch")
            and not getattr(args, "yes", False)
            and not getattr(args, "json", False)
            and not getattr(args, "ndjson", False)
        ):
            try:
                entered = input("URL: ").strip()
            except (EOFError, KeyboardInterrupt):
                entered = ""
            if entered:
                items.append({"url": entered})
        if not items:
            raise AriaDMError("USAGE", "no URL provided (pass URL(s), -f FILE or --jsonl-in)")

    deduped: list[dict] = []
    seen: set[tuple] = set()
    for item in items:
        key = (item.get("url"), item.get("quality"), item.get("output"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


# ------------------------------------------------------------------------ helpers
def make_sniffer(args, reporter: Reporter) -> VideoSniffer:
    headed_ok = bool(getattr(args, "headed", False)) or sys.stdin.isatty()
    return VideoSniffer(
        engine=getattr(args, "engine", "auto"),
        timeout=getattr(args, "timeout", 30),
        no_browser=bool(getattr(args, "no_browser", False)),
        headless=False if getattr(args, "headed", False) else "auto",
        headed_ok=headed_ok,
        cdp_url=getattr(args, "cdp", None),
        profile_dir=getattr(args, "profile", None),
        cookies_file=getattr(args, "cookies", None),
        cookies_from_browser=getattr(args, "cookies_from_browser", None),
        click=getattr(args, "click", None),
        no_cache=bool(getattr(args, "no_cache", False)),
        ephemeral=bool(getattr(args, "ephemeral", False)),
        proxy=getattr(args, "proxy", None),
        allow_private=bool(getattr(args, "allow_private", False)),
        verbose=bool(getattr(args, "verbose", False)),
        log=lambda msg: reporter.debug(msg),
    )


def variant_size(variant: Variant) -> int | None:
    return variant.filesize or estimate_size(variant.duration, variant.bandwidth)


def render_print(template: str, data: dict) -> str:
    rendered = re.sub(
        r"%\((\w+)\)s",
        lambda match: str(data.get(match.group(1), "")),
        template or "",
    )
    if rendered == (template or "") and template in data:
        rendered = str(data[template])
    return rendered


def print_info(result: ResolveResult, selected: Variant | None, reporter: Reporter) -> None:
    if reporter.quiet:
        return
    reporter.text(f"Title:  {result.title}")
    reporter.text(f"Engine: {result.engine}")
    if result.challenge:
        reporter.text(f"Challenge: {result.challenge}")
    reporter.text("")
    reporter.text(f"{'#':<3} {'RESOLUTION':<12} {'SIZE':<10} {'KIND':<6} {'CODECS'}")
    reporter.text("-" * 60)
    for index, variant in enumerate(result.variants, 1):
        size = variant_size(variant)
        marker = "*" if selected is not None and variant is selected else " "
        reporter.text(
            f"{marker}{index:<2} {variant.label:<12} "
            f"{(format_bytes(size) if size else '--'):<10} "
            f"{variant.kind:<6} {variant.codecs or ''}"
        )
    reporter.text("")


def choose_variant(result: ResolveResult, quality: str | None, args,
                   reporter: Reporter) -> Variant:
    variant = select_variant(result.variants, quality or "best")
    if variant is None:
        raise AriaDMError("NO_STREAM", "no playable variant found")
    interactive = (
        getattr(args, "command", "") == "get"
        and not quality
        and not getattr(args, "yes", False)
        and not getattr(args, "json", False)
        and not getattr(args, "ndjson", False)
        and not getattr(args, "dry_run", False)
        and sys.stdin.isatty()
        and len(result.variants) > 1
    )
    if not interactive:
        return variant
    print_info(result, variant, reporter)
    try:
        choice = input(f"Choose variant [1-{len(result.variants)}] (Enter = best): ").strip()
    except (EOFError, KeyboardInterrupt):
        return variant
    if not choice:
        return variant
    try:
        index = int(choice) - 1
        if 0 <= index < len(result.variants):
            return result.variants[index]
    except ValueError:
        pass
    reporter.warn("invalid choice, using best")
    return variant


def build_plan_for(result: ResolveResult, variant: Variant, item: dict, args):
    quality = item.get("quality") or getattr(args, "quality", None) or "best"
    return build_plan(
        variant,
        title=result.title,
        dest_dir=item.get("dir") or getattr(args, "dir", "~/Downloads"),
        output=item.get("output") or getattr(args, "output", None),
        connections=getattr(args, "connections", 16),
        referer=result.referer,
        user_agent=result.user_agent,
        cookies_file=getattr(args, "cookies", None),
        cookies_header=result.cookies or None,
        cookies_from_browser=getattr(args, "cookies_from_browser", None),
        proxy=getattr(args, "proxy", None),
        archive=getattr(args, "archive", None),
        resume=bool(getattr(args, "resume", True)),
        socket_timeout=getattr(args, "timeout", 30),
        retries=getattr(args, "retries", 2),
    ), quality


# ------------------------------------------------------------------------ outcomes
@dataclass
class Outcome:
    job_id: str
    url: str
    ok: bool
    payload: dict = field(default_factory=dict)
    exit_code: int = 0
    file: str | None = None
    bytes: int | None = None
    skipped: bool = False
    data: dict = field(default_factory=dict)
    result: ResolveResult | None = None
    variant: Variant | None = None
    plan: object | None = None


def error_outcome(job: str, url: str, exc: AriaDMError, reporter: Reporter) -> Outcome:
    payload = {"ev": "job_error", "id": job, "url": url, "code": exc.code, "msg": exc.message}
    reporter.event("job_error", id=job, url=url, code=exc.code, msg=exc.message)
    write_job_manifest(job, {
        "id": job, "url": url, "status": "error",
        "error": exc.code, "msg": exc.message,
    })
    return Outcome(job, url, False, payload, int(exc.exit_code),
                   data={"url": url, "error": exc.code, "msg": exc.message})


def apply_error(outcome: Outcome, exc: AriaDMError, reporter: Reporter) -> Outcome:
    outcome.ok = False
    outcome.exit_code = int(exc.exit_code)
    outcome.payload = {
        "ev": "job_error", "id": outcome.job_id, "url": outcome.url,
        "code": exc.code, "msg": exc.message,
    }
    outcome.data.update({"error": exc.code, "msg": exc.message})
    reporter.event("job_error", id=outcome.job_id, url=outcome.url,
                   code=exc.code, msg=exc.message)
    write_job_manifest(outcome.job_id, {
        "id": outcome.job_id, "url": outcome.url, "status": "error",
        "error": exc.code, "msg": exc.message,
    })
    return outcome


def prepare_item(item: dict, args, reporter: Reporter, sniffer: VideoSniffer) -> Outcome:
    url = item["url"]
    quality = item.get("quality") or getattr(args, "quality", None) or "best"
    job = job_id(url, quality)
    reporter.event("job_start", id=job, url=url, engine=getattr(args, "engine", "auto"))

    if getattr(args, "resume", True) and not getattr(args, "dry_run", False):
        existing = completed_file_from_manifest(job)
        if existing:
            size = os.path.getsize(existing) if os.path.exists(existing) else None
            payload = {"ev": "job_done", "id": job, "url": url, "file": existing,
                       "bytes": size, "cached": True}
            reporter.event("job_done", id=job, url=url, file=existing, bytes=size, cached=True)
            return Outcome(job, url, True, payload, 0, existing, size, skipped=True,
                           data={"url": url, "file": existing, "bytes": size})

    write_job_manifest(job, {
        "id": job, "url": url, "quality": quality,
        "status": "resolving", "engine": getattr(args, "engine", "auto"),
    })

    try:
        result = sniffer.resolve(url, quality=quality, retries=getattr(args, "retries", 2))
    except AriaDMError as exc:
        return error_outcome(job, url, exc, reporter)
    except Exception as exc:  # defensive: never leak a traceback to an agent
        return error_outcome(job, url, AriaDMError("INTERNAL", str(exc)), reporter)

    reporter.event(
        "resolved", id=job, url=url, title=result.title, engine=result.engine,
        variants=[variant.public_dict() for variant in result.variants],
    )

    try:
        variant = choose_variant(result, item.get("quality") or getattr(args, "quality", None),
                                 args, reporter)
    except AriaDMError as exc:
        return error_outcome(job, url, exc, reporter)

    data = {
        "id": job, "url": url, "title": result.title, "engine": result.engine,
        "height": variant.height, "kind": variant.kind, "referer": result.referer,
    }

    if getattr(args, "command", "") == "info":
        if not getattr(args, "print_field", None):
            print_info(result, variant, reporter)
        payload = {
            "ev": "resolved", "id": job, "url": url, "title": result.title,
            "engine": result.engine, "challenge": result.challenge,
            "variants": [v.to_dict() for v in result.variants],
            "selected": variant.to_dict(),
        }
        return Outcome(job, url, True, payload, 0, data=data, result=result, variant=variant)

    try:
        plan, quality = build_plan_for(result, variant, item, args)
    except AriaDMError as exc:
        return error_outcome(job, url, exc, reporter)

    data["plan_engine"] = plan.engine
    if getattr(args, "dry_run", False):
        payload = {"ev": "plan", "id": job, "url": url, "title": result.title,
                   "plan": plan.to_dict()}
        reporter.event("plan", id=job, url=url, title=result.title, plan=plan.to_dict())
        if not getattr(args, "print_field", None):
            reporter.text(f"Plan for {url}")
            reporter.text(f"  engine: {plan.engine}")
            reporter.text(f"  output: {plan.output_template}")
            reporter.text(f"  argv:   {' '.join(plan.argv)}")
        return Outcome(job, url, True, payload, 0, data=data, result=result,
                       variant=variant, plan=plan)

    write_job_manifest(job, {
        "id": job, "url": url, "quality": quality, "status": "queued",
        "engine": plan.engine, "title": result.title,
        "variants": [v.to_dict() for v in result.variants],
        "selected": variant.to_dict(),
        "output": plan.output_template,
    })
    return Outcome(job, url, True, data=data, result=result,
                   variant=variant, plan=plan)


def execute_prepared(outcome: Outcome, args, reporter: Reporter) -> Outcome:
    if outcome.plan is None or not outcome.ok:
        return outcome
    plan = outcome.plan
    reporter.log(f"[{outcome.job_id}] {plan.engine}: {plan.url}")

    task_entry = {
        "id": outcome.job_id,
        "url": outcome.url,
        "title": outcome.data.get("title") or "CLI Download",
        "progress": 0.0,
        "size": "--",
        "speed": "Đang tải...",
        "eta": "--",
        "status": "downloading",
        "engine": getattr(plan, "engine", ""),
        "file_path": "",
    }
    task_store.upsert_task(outcome.job_id, task_entry, notify_daemon=True)
    last_sync = [time.time()]

    def on_progress(payload: dict) -> None:
        reporter.event("progress", id=outcome.job_id, **payload)
        reporter.progress(payload.get("pct", 0.0), payload.get("speed"), payload.get("eta"))
        now = time.time()
        if now - last_sync[0] >= 1.0:
            task_store.upsert_task(outcome.job_id, {
                "progress": payload.get("pct", 0.0),
                "speed": payload.get("speed") or "--",
                "eta": payload.get("eta") or "--",
                "size": payload.get("size") or "--",
                "status": "downloading",
            }, notify_daemon=True)
            last_sync[0] = now

    try:
        download = run_plan(plan, on_progress=on_progress, on_log=reporter.debug)
    except KeyboardInterrupt:
        task_store.upsert_task(outcome.job_id, {"status": "cancelled", "speed": "Đã huỷ"}, notify_daemon=True)
        raise
    except Exception as exc:
        task_store.upsert_task(outcome.job_id, {"status": "error", "speed": str(exc)}, notify_daemon=True)
        return apply_error(outcome, AriaDMError("INTERNAL", str(exc)), reporter)

    if not download.ok:
        err_msg = download.error_msg or "download failed"
        if (download.error_code or "INTERNAL") == "INTERNAL" and download.log_tail:
            err_lines = [ln for ln in download.log_tail if "error" in ln.lower() and "cookie:" not in ln.lower()]
            detail = (err_lines[-1] if err_lines else download.log_tail[-1]).strip()
            if detail and "cookie:" not in detail.lower():
                err_msg = f"{err_msg}: {detail[:180]}"
        task_store.upsert_task(outcome.job_id, {"status": "error", "speed": err_msg}, notify_daemon=True)
        exc = AriaDMError(download.error_code or "INTERNAL", err_msg)
        return apply_error(outcome, exc, reporter)

    task_store.upsert_task(outcome.job_id, {
        "progress": 100.0,
        "speed": "Hoàn thành",
        "eta": "--",
        "status": "completed",
        "file_path": download.file or "",
    }, notify_daemon=True)

    outcome.file = download.file
    outcome.bytes = download.bytes
    outcome.data.update({"file": download.file, "bytes": download.bytes})
    outcome.payload = {
        "ev": "job_done", "id": outcome.job_id, "url": outcome.url,
        "file": download.file, "bytes": download.bytes,
        "engine": getattr(plan, "engine", ""),
    }
    write_job_manifest(outcome.job_id, {
        "id": outcome.job_id, "url": outcome.url, "status": "done",
        "engine": getattr(plan, "engine", ""), "file": download.file,
        "bytes": download.bytes, "title": outcome.data.get("title"),
        "finished_at": time.time(),
    })
    reporter.event("job_done", id=outcome.job_id, url=outcome.url,
                   file=download.file, bytes=download.bytes,
                   engine=getattr(plan, "engine", ""))
    if not reporter.json_mode and not reporter.ndjson and not reporter.quiet:
        reporter.text(f"done: {download.file or '(unknown file)'}"
                      f" ({format_bytes(download.bytes)})")
    return outcome


def summary_of(outcomes: list[Outcome]) -> dict:
    ok = sum(1 for o in outcomes if o.ok)
    return {
        "total": len(outcomes),
        "ok": ok,
        "failed": len(outcomes) - ok,
        "skipped": sum(1 for o in outcomes if o.skipped),
    }


def exit_code_for(outcomes: list[Outcome]) -> int:
    if not outcomes:
        return int(ExitCode.USAGE)
    failures = [o for o in outcomes if not o.ok]
    if not failures:
        return int(ExitCode.OK)
    if len(failures) < len(outcomes):
        return int(ExitCode.PARTIAL)
    return int(failures[0].exit_code or ExitCode.UNSUPPORTED)


# ------------------------------------------------------------------------- commands
def cmd_run(args, reporter: Reporter) -> int:
    items = collect_items(args)
    if args.command == "batch" and not items:
        raise AriaDMError("USAGE", "batch needs -f FILE or --jsonl-in")

    sniffer = make_sniffer(args, reporter)
    outcomes: list[Outcome] = []
    try:
        # Resolve sequentially: one process = one browser, and Playwright's sync
        # API must stay on the thread that created it.
        for item in items:
            outcomes.append(prepare_item(item, args, reporter, sniffer))
    finally:
        sniffer.close()

    prepared = [o for o in outcomes if o.plan is not None and o.ok
                and not getattr(args, "dry_run", False)]
    if prepared:
        concurrency = max(1, int(getattr(args, "concurrency", 2)))
        if concurrency == 1:
            for outcome in prepared:
                execute_prepared(outcome, args, reporter)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = {pool.submit(execute_prepared, outcome, args, reporter): outcome
                           for outcome in prepared}
                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception as exc:
                        original = futures[future]
                        apply_error(original, AriaDMError("INTERNAL", str(exc)), reporter)

    summary = summary_of(outcomes)
    reporter.event("summary", **summary)

    if getattr(args, "print_field", None):
        for outcome in outcomes:
            data = dict(outcome.data)
            data.setdefault("ok", outcome.ok)
            reporter.print_field(render_print(args.print_field, data))
    elif reporter.json_mode:
        if len(outcomes) == 1:
            reporter.result(outcomes[0].payload or {
                "ev": "job_done" if outcomes[0].ok else "job_error",
                "id": outcomes[0].job_id, "url": outcomes[0].url,
            })
        else:
            reporter.result({"summary": summary, "jobs": [o.payload for o in outcomes]})
    elif not reporter.ndjson and args.command != "info":
        for outcome in outcomes:
            if not outcome.ok:
                reporter.error(f"[{outcome.job_id}] {outcome.payload.get('code')}: "
                               f"{outcome.payload.get('msg')}")
        if len(outcomes) > 1:
            reporter.log(f"summary: {summary['ok']}/{summary['total']} ok, "
                         f"{summary['failed']} failed")

    return exit_code_for(outcomes)


def cmd_doctor(args, reporter: Reporter) -> int:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, required: bool = False) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail,
                       "required": bool(required)})

    add("python", sys.version_info >= (3, 9), sys.version.split()[0], True)

    ytdlp = find_ytdlp()
    version = "not found"
    if ytdlp:
        try:
            import subprocess
            version = subprocess.run([ytdlp, "--version"], capture_output=True,
                                     text=True, timeout=10).stdout.strip() or "unknown"
        except Exception:
            version = "error"
    add("yt-dlp", bool(ytdlp), version or (ytdlp or "not found"), True)

    aria2 = find_aria2c()
    add("aria2c", bool(aria2), aria2 or "not found (needed for direct files/torrents)")

    ffmpeg = find_ffmpeg()
    add("ffmpeg", bool(ffmpeg), ffmpeg or "not found", True)

    brave = find_browser_executable()
    add("brave/chromium", bool(brave), brave or "not found (browser engine disabled)")

    playwright = importlib.util.find_spec("playwright") is not None
    add("playwright", playwright, "installed" if playwright else "pip install 'ariadm[browser]'")

    patchright = importlib.util.find_spec("patchright") is not None
    add("patchright", patchright, "installed" if patchright else "optional [stealth]")

    nm3u8 = find_nm3u8dl()
    add("N_m3u8DL-RE", bool(nm3u8), nm3u8 or "optional")

    streamlink = find_streamlink()
    add("streamlink", bool(streamlink), streamlink or "optional (live streams)")

    cache_ok = True
    cache_detail = str(paths.cache_dir())
    try:
        directory = paths.ensure_dir(paths.cache_dir())
        probe = directory / ".doctor"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        cache_ok = False
        cache_detail = f"{cache_detail}: {exc}"
    add("cache writable", cache_ok, cache_detail, True)

    required_ok = all(c["ok"] for c in checks if c["required"])
    if reporter.json_mode:
        reporter.result({"ok": required_ok, "checks": checks})
    elif not reporter.quiet:
        for check in checks:
            if check["ok"]:
                mark = "ok  "
            elif check["required"]:
                mark = "FAIL"
            else:
                mark = "--  "
            reporter.text(f"[{mark}] {check['name']:<16} {check['detail']}")
        reporter.text("")
        reporter.text("environment OK" if required_ok else "missing required tools")
    return int(ExitCode.OK) if required_ok else int(ExitCode.UNSUPPORTED)


def cmd_tasks(args, reporter: Reporter) -> int:
    if getattr(args, "clear", False):
        count = task_store.clear_completed_tasks()
        reporter.text(f"Cleared {count} completed tasks.")
        return 0
    all_tasks = task_store.load_tasks()
    if getattr(args, "json", False):
        print(json.dumps(list(all_tasks.values()), ensure_ascii=False, indent=2))
        return 0
    if not all_tasks:
        reporter.text("No tasks found.")
        return 0
    reporter.text(f"{'ID':<10} {'STATUS':<12} {'PROGRESS':<10} {'SPEED':<14} {'SIZE':<10} {'TITLE'}")
    reporter.text("-" * 75)
    for t in sorted(all_tasks.values(), key=lambda x: x.get("created_at", 0), reverse=True):
        tid = str(t.get("id", "--"))[:8]
        status = str(t.get("status", "--"))[:10]
        prog = f"{float(t.get('progress', 0.0)):.1f}%"
        spd = str(t.get("speed", "--"))[:12]
        sz = str(t.get("size", "--"))[:8]
        title = str(t.get("title", "--"))[:24]
        reporter.text(f"{tid:<10} {status:<12} {prog:<10} {spd:<14} {sz:<10} {title}")
    return 0


def cmd_serve(args, reporter: Reporter) -> int:
    token = args.token or os.environ.get("ARIADM_TOKEN")
    host = args.host

    def make_args(**overrides):
        values = {
            "engine": args.engine, "timeout": args.timeout,
            "no_browser": args.no_browser, "headed": False,
            "cdp": None, "profile": None, "cookies": None,
            "cookies_from_browser": None, "click": None,
            "no_cache": False, "ephemeral": False, "proxy": None,
            "allow_private": bool(args.allow_private), "verbose": args.verbose,
            "connections": 16, "dir": "~/Downloads", "output": None,
            "quality": None, "archive": None, "resume": True,
            "retries": 2, "dry_run": False, "print_field": None,
            "command": "info", "yes": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"AriaDM/{__version__}"

        def log_message(self, fmt, *log_args):
            reporter.debug(f"{self.address_string()} {fmt % log_args}")

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorised(self) -> bool:
            origin = self.headers.get("Origin")
            if origin and not (origin.startswith("chrome-extension://")
                               or origin in ("http://127.0.0.1", "http://localhost")):
                return False
            if not token:
                return True
            header = self.headers.get("X-AriaDM-Token")
            if header == token:
                return True
            query = parse_qs(urlparse(self.path).query)
            return query.get("token", [None])[0] == token

        def do_GET(self):
            if not self._authorised():
                self._json(403, {"error": "forbidden"})
                return
            if urlparse(self.path).path == "/health":
                self._json(200, {"ok": True, "version": __version__,
                                 "pid": os.getpid()})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._authorised():
                self._json(403, {"error": "forbidden"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                self._json(400, {"error": "invalid JSON"})
                return
            url = (body.get("url") or "").strip()
            if not url:
                self._json(400, {"error": "missing url"})
                return
            path = urlparse(self.path).path
            if path not in ("/resolve", "/download"):
                self._json(404, {"error": "not found"})
                return
            local_args = make_args(
                quality=body.get("quality"),
                dir=body.get("dir") or "~/Downloads",
                output=body.get("output"),
                cookies=body.get("cookies"),
            )
            sniffer = make_sniffer(local_args, reporter)
            try:
                result = sniffer.resolve(url, quality=body.get("quality") or "best")
                variant = select_variant(result.variants, body.get("quality"))
                if variant is None:
                    raise AriaDMError("NO_STREAM", "no variant")
                payload = {
                    "ok": True, "url": url, "title": result.title,
                    "engine": result.engine,
                    "variants": [v.to_dict() for v in result.variants],
                }
                if path == "/resolve":
                    self._json(200, payload)
                    return
                plan = build_plan_for(result, variant, body, local_args)
                plan = plan[0] if isinstance(plan, tuple) else plan
                download = run_plan(plan)
                if not download.ok:
                    raise AriaDMError(download.error_code or "INTERNAL",
                                      download.error_msg or "download failed")
                payload.update({"file": download.file, "bytes": download.bytes})
                self._json(200, payload)
            except AriaDMError as exc:
                self._json(int(exc.exit_code), {"ok": False, **exc.to_dict()})
            except Exception as exc:
                self._json(500, {"ok": False, "code": "INTERNAL", "msg": str(exc)})
            finally:
                sniffer.close()

    try:
        server = ThreadingHTTPServer((host, args.port), Handler)
    except OSError as exc:
        raise AriaDMError("USAGE", f"cannot bind {host}:{args.port}: {exc}") from exc
    reporter.log(f"ariadm serve listening on http://{host}:{args.port}"
                 + (" (token required)" if token else ""))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        reporter.log("stopping")
    finally:
        server.server_close()
    return int(ExitCode.OK)


def main(argv: list[str] | None = None) -> int:
    compat.configure_stdio_utf8()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(normalise_argv(argv))

    if getattr(args, "json", False) and getattr(args, "ndjson", False):
        parser.error("--json and --ndjson are mutually exclusive")
    if getattr(args, "print_field", None) and (
        getattr(args, "json", False) or getattr(args, "ndjson", False)
    ):
        parser.error("--print cannot be combined with --json/--ndjson")

    if args.command != "serve" and not getattr(args, "dry_run", False):
        daemon_ctl.ensure_daemon_running()

    if args.command is None:
        parser.print_help()
        return int(ExitCode.USAGE)

    reporter = Reporter(
        json_mode=getattr(args, "json", False),
        ndjson=getattr(args, "ndjson", False),
        quiet=getattr(args, "quiet", False),
        verbose=getattr(args, "verbose", False),
    )

    try:
        if args.command == "doctor":
            return cmd_doctor(args, reporter)
        if args.command == "serve":
            return cmd_serve(args, reporter)
        if args.command in ("tasks", "list", "ps"):
            return cmd_tasks(args, reporter)
        return cmd_run(args, reporter)
    except AriaDMError as exc:
        reporter.error(exc.message)
        if reporter.json_mode:
            reporter.result({"ev": "job_error", "code": exc.code, "msg": exc.message})
        elif reporter.ndjson:
            reporter.event("job_error", code=exc.code, msg=exc.message)
        return int(exc.exit_code)
    except KeyboardInterrupt:
        reporter.error("cancelled")
        return 130


if __name__ == "__main__":
    sys.exit(main())
