"""`python3 -m releaseverifier`: one verification run, or `--release vX.Y.Z --print` to seed a record.

The platform chart's CronJob passes the repository pairs, the release workflow, the image family and the
predicate type from its values, so no list of them lives here.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from kubernetes import client as k8s
from kubernetes import config as k8s_config
from kubernetes.config.config_exception import ConfigException

from .fetch import new_client
from .record import Record
from .registry import Registry
from .runner import run_once, seed_entries
from .verify import Pair, Settings
from .versions import parse_version

log = logging.getLogger("releaseverifier")


def _pair(text: str) -> Pair:
    repository, _, builder = text.partition("=")
    if not repository or not builder:
        raise argparse.ArgumentTypeError(f"{text!r} is not REPOSITORY=BUILDER")
    return Pair(repository, builder)


def _release(text: str) -> str:
    version = text.removeprefix("v")
    if not text.startswith("v") or parse_version(version) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a stable release tag vX.Y.Z")
    return version


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="releaseverifier", description=__doc__.splitlines()[0])
    parser.add_argument("--repository", dest="pairs", action="append", type=_pair, required=True,
                        metavar="REPOSITORY=BUILDER",
                        help="a cell image repository and the GitHub repository that builds it; repeat per pair")
    parser.add_argument("--workflow", required=True, help="the release workflow path in the builder repository")
    parser.add_argument("--family", required=True, help="the image family that the proof must name")
    # Repeated: the signer moves between two predicate types, and an image carrying either one passes.
    parser.add_argument("--predicate-type", dest="predicate_types", action="append", required=True,
                        metavar="URI", help="a predicate type that the family attestation may carry; repeat per type")
    parser.add_argument("--gh", default="/usr/local/bin/gh", help="the pinned gh binary")
    # The names the record manifest fixes (qualification-record.yaml), and cellctl reads the same ones.
    parser.add_argument("--namespace", default="exomem-release-policy")
    parser.add_argument("--record", default="current")
    parser.add_argument("--release", type=_release, metavar="vX.Y.Z",
                        help="seed mode: verify this release and print its record entries")
    parser.add_argument("--print", action="store_true", dest="print_only",
                        help="required with --release: print the entries and write nothing")
    parser.add_argument("--deadline-seconds", type=float, default=None, metavar="S",
                        help="the Job's activeDeadlineSeconds; each candidate gets an even share of "
                             "the time that remains")
    return parser  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if (args.release is None) != (not args.print_only):
        parser.error("--release and --print go together: seed mode only prints")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    # httpx logs every URL at INFO, and a ghcr blob redirect carries a signed CDN query string.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings(args.workflow, args.family, tuple(args.predicate_types), args.gh)
    with new_client() as http:
        registry = Registry(http)
        if args.release is not None:
            entries, summary = seed_entries(registry, http, args.pairs, settings, args.release)
            if entries:
                print(json.dumps(entries, indent=2, sort_keys=True))
            return summary.exit_code or (0 if entries else 1)
        try:
            k8s_config.load_incluster_config()
        except (ConfigException, OSError) as error:
            log.error("failed: the in-cluster Kubernetes configuration could not be loaded: %s", error)
            return 1
        record = Record(k8s.CustomObjectsApi(), args.namespace, args.record)
        deadline = None if args.deadline_seconds is None else time.monotonic() + args.deadline_seconds
        return run_once(record, registry, http, args.pairs, settings, deadline=deadline).exit_code
