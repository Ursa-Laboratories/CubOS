"""Independent SiLA client for the CubOS appliance features."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from uuid import uuid4

from sila.client import Client, ClientConfig
from sila.framework import SiLAError


NAMESPACE = "ai.ursalabs/cubos.appliance"


def command(client: Client, feature: str, name: str):
    return client.get_command(f"{NAMESPACE}/{feature}/v1/Command/{name}")


def show(value) -> None:
    print(json.dumps(value, indent=2, default=str), flush=True)


async def observe_status(execution) -> None:
    async for info in await execution.subscribe_status():
        show({"execution_status": info.status.name, "progress": info.progress})


async def observe_progress(execution) -> None:
    async for response in await execution.subscribe_intermediate_responses():
        show(response)


async def run(args: argparse.Namespace) -> None:
    client = Client(ClientConfig(
        hostname=args.host,
        port=args.port,
        tls=args.ca is not None,
        root_certificates=args.ca.read_bytes() if args.ca else None,
        default_timeout=10_000,
    ))
    async with client:
        if args.action == "inspect":
            show({"name": await client.get_server_name(), "uuid": await client.get_server_uuid()})
            features = await client.get_implemented_features()
            show({"features": features})
            for name in ("SoftwareVersion", "ServiceAvailable", "HardwareConnectionState", "ExecutionState", "ActiveRunId"):
                value = await client.get_property(f"{NAMESPACE}/CubStatus/v1/Property/{name}").read()
                show({name: value})
            show(await command(client, "ProtocolExecution", "ListProtocols").execute())
            if args.feature_dir:
                args.feature_dir.mkdir(parents=True, exist_ok=True)
                for identifier in features:
                    filename = identifier.replace("/", "_") + ".sila.xml"
                    (args.feature_dir / filename).write_text(await client.get_feature_definition(identifier), encoding="utf-8")
        elif args.action == "execute":
            run_id = args.run_id or str(uuid4())
            show({"run_id": run_id, "protocol": args.protocol})
            execution = await command(client, "ProtocolExecution", "ExecuteProtocol").execute({
                "ProtocolName": args.protocol, "RunId": run_id,
            })
            show({"execution_uuid": execution.command_execution_uuid})
            await asyncio.gather(observe_progress(execution), observe_status(execution))
            show(await execution.get_responses())
        elif args.action == "get-run":
            response = await command(client, "RunResults", "GetRun").execute({"RunId": args.run_id})
            show(json.loads(response["RunJson"]))
        elif args.action == "artifacts":
            show(await command(client, "RunResults", "GetArtifacts").execute({"RunId": args.run_id}))
        elif args.action == "download":
            response = await command(client, "RunResults", "GetArtifact").execute({
                "RunId": args.run_id, "ArtifactName": args.artifact,
            })
            args.output.write_bytes(response["Content"])
            show({"saved": str(args.output), "bytes": len(response["Content"])})
        elif args.action == "cancel":
            show(await command(client, "ProtocolExecution", "CancelRun").execute({"RunId": args.run_id}))
        elif args.action == "status":
            show(await client.get_property(f"{NAMESPACE}/ApplianceState/v1/Property/CurrentStatus").read())
            show(await command(client, "ControlSession", "GetControlState").execute())
        elif args.action == "recover":
            run_id = args.run_id or (await command(client, "RunRecovery", "GetActiveRun").execute())["RunId"]
            show({"runs": (await command(client, "RunRecovery", "ListRuns").execute(
                {"StateFilter": "any", "Limit": args.limit},
            ))["Runs"]})
            if not run_id:
                show({"recovered": None, "reason": "no active run; pass --run-id to observe a finished run"})
                return
            execution = await command(client, "RunRecovery", "ObserveRun").execute({"RunId": run_id})
            await observe_progress(execution)
            show({"recovered": run_id, "state": (await execution.get_responses())["State"]})
            await show_run_data(client, run_id)
        elif args.action == "run-data":
            await show_run_data(client, args.run_id)
        elif args.action == "errors":
            show(await command(client, "ErrorReporting", "GetClockStatus").execute())
            show(await command(client, "ErrorReporting", "GetErrors").execute(
                {"AfterSequence": args.after, "RunId": args.run_id or "", "Limit": args.limit},
            ))
        elif args.action == "controlled-run":
            await controlled_run(client, args)


async def show_run_data(client: Client, run_id: str) -> None:
    data = json.loads((await command(client, "RunData", "GetRunData").execute({"RunId": run_id}))["RunDataJson"])
    show({key: data[key] for key in ("run_id", "state", "mode", "execution_context", "failure", "measurements", "artifacts")})


async def controlled_run(client: Client, args: argparse.Namespace) -> None:
    """Acquire control, run with a heartbeat, always release, then fetch typed run data."""
    run_id = args.run_id or str(uuid4())
    grant = await command(client, "ControlSession", "AcquireControl").execute(
        {"ClientName": args.client_name, "LeaseTimeout": args.lease},
    )
    token, lease = grant["ControlToken"], grant["AppliedLeaseTimeout"]
    show({"run_id": run_id, "owner": args.client_name, "lease_timeout_s": lease})

    async def heartbeat():
        while True:
            await asyncio.sleep(max(lease / 3, 0.2))
            await command(client, "ControlSession", "RenewControl").execute({"ControlToken": token})

    beat = asyncio.create_task(heartbeat())
    try:
        execution = await command(client, "ControlSession", "ExecuteProtocolWithControl").execute(
            {"ProtocolName": args.protocol, "RunId": run_id, "ControlToken": token},
        )
        await asyncio.gather(observe_progress(execution), observe_status(execution))
        show({"state": (await execution.get_responses())["State"]})
    finally:
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)
        await command(client, "ControlSession", "ReleaseControl").execute({"ControlToken": token})
    await show_run_data(client, run_id)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--host", default="127.0.0.1")
    result.add_argument("--port", type=int, default=50051)
    result.add_argument("--ca", type=Path, help="Trust this PEM certificate and use TLS")
    actions = result.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="Read identity, status, presets, and feature definitions")
    inspect.add_argument("--feature-dir", type=Path)
    execute = actions.add_parser("execute", help="Run a preset and observe status and intermediate responses")
    execute.add_argument("protocol", nargs="?", default="mock-measurement")
    execute.add_argument("--run-id", help="Persist this ID before submitting; retrieve it after a disconnect")
    for action in ("get-run", "artifacts", "cancel"):
        actions.add_parser(action).add_argument("run_id")
    actions.add_parser("status", help="Read cached readiness, motion, and control-session state")
    recover = actions.add_parser("recover", help="Find the active (or given) run and observe it without submitting")
    recover.add_argument("--run-id")
    recover.add_argument("--limit", type=int, default=10)
    actions.add_parser("run-data", help="Typed run data with execution identity and artifact digests").add_argument("run_id")
    errors = actions.add_parser("errors", help="Clock semantics and journaled structured errors")
    errors.add_argument("--after", type=int, default=0)
    errors.add_argument("--run-id")
    errors.add_argument("--limit", type=int, default=100)
    controlled = actions.add_parser("controlled-run", help="Acquire control, run with a heartbeat, release, fetch data")
    controlled.add_argument("protocol", nargs="?", default="mock-measurement")
    controlled.add_argument("--run-id")
    controlled.add_argument("--client-name", default="reference-client")
    controlled.add_argument("--lease", type=int, default=30)
    download = actions.add_parser("download")
    download.add_argument("run_id")
    download.add_argument("artifact")
    download.add_argument("output", type=Path)
    return result


def main() -> int:
    try:
        asyncio.run(run(parser().parse_args()))
    except (SiLAError, OSError, ValueError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Observation ended. Retrieve the original run ID to check its state.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
