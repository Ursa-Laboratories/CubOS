"""SiLA lifecycle and HTTP-only delegation to the CubOS runtime."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from unitelabs.cdk import Connector, ConnectorBaseConfig, SiLAServerConfig
from unitelabs.cdk.config.connector_base_config import DiscoveryConfig
from unitelabs.cdk.features.core.connection_configuration_service import ConnectionConfigurationService

from . import __version__
from .backend import CubOSBackend
from .config import Settings
from .control import ControlSessionManager
from .errors import BackendError
from .faults import FaultInjector, FaultyBackend
from .features import CubStatus, ProtocolExecution, RunResults
from .features_extended import (
    ApplianceState, ControlSession, ErrorReporting, FaultInjection, InstrumentState, RunData, RunRecovery,
)
from .journal import ErrorJournal
from .monitor import StatusMonitor
from .self_state import InstrumentRecords, configured_instruments


log = logging.getLogger(__name__)


class Services:
    """Shared state for every feature of one SiLA server."""

    def __init__(self, settings: Settings, backend):
        self.settings = settings
        self.faults = FaultInjector(settings.request_timeout_s) if settings.fault_injection else None
        self.backend = FaultyBackend(backend, self.faults) if self.faults is not None else backend
        self.fault_session = None
        journal_path = settings.state_dir / "errors.jsonl" if settings.state_dir else None
        self.journal = ErrorJournal(journal_path, server_uuid=settings.server_uuid)
        self._error_event = asyncio.Event()
        self.journal.add_listener(lambda _record: self._signal_errors())
        self.control = ControlSessionManager(
            lease_timeout_s=settings.control_lease_timeout_s,
            loss_action=settings.control_loss_action,
            required=settings.control_required,
        )
        self.monitor = StatusMonitor(
            self.backend, self.control,
            refresh_interval_s=settings.status_refresh_interval_s,
            stale_after_s=settings.status_stale_after_s,
        )
        self.control.on_loss = self._on_loss
        self.control.active_run_provider = lambda: self.monitor.current()["active_run_id"]
        self.control.add_listener(self._control_changed)
        self._tasks: set[asyncio.Task] = set()
        self.records = InstrumentRecords(settings)
        self.feature_names: list[str] = []

    def _control_changed(self) -> None:
        with contextlib.suppress(RuntimeError):
            self.monitor.notify()

    def _signal_errors(self) -> None:
        event, self._error_event = self._error_event, asyncio.Event()
        event.set()

    async def wait_errors(self) -> None:
        await self._error_event.wait()

    def instrument_names(self) -> set[str]:
        return set(configured_instruments(self.settings))

    def _on_loss(self, loss: dict) -> None:
        self.journal.record(
            "control_loss_latched",
            f"control session of {loss['owner']!r} lost: no heartbeat within {loss['lease_timeout_s']} s",
            command="ControlSessionWatchdog", run_id=loss.get("run_id_at_loss") or None, origin="sila_service",
            details=loss,
        )
        run_id = loss.get("run_id_at_loss")
        if self.settings.control_loss_action != "cancel_active_run" or not run_id:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._cancel_after_loss(run_id))
        except RuntimeError:
            self.control.record_loss_action("cancel_failed:no_event_loop")
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _cancel_after_loss(self, run_id: str) -> None:
        try:
            record = await self.backend.cancel_run(run_id)
            self.control.record_loss_action(f"cancel_requested:{record.get('state', 'unknown')}")
        except BackendError as error:
            self.control.record_loss_action(f"cancel_failed:{error.code}")


class CubOSConnector(Connector):
    def __init__(self, settings: Settings, *, backend: CubOSBackend | None = None):
        self.settings = settings
        config = ConnectorBaseConfig(
            sila_server=SiLAServerConfig(
                uuid=settings.server_uuid,
                name=settings.server_name,
                type="CubOS",
                description="CubOS appliance protocols, runtime status, and persisted run results.",
                vendor_url="https://github.com/Ursa-Laboratories/CubOS",
                version=__version__,
                hostname=settings.host,
                port=settings.port,
                tls=settings.certificate is not None,
                certificate_chain=settings.certificate,
                private_key=settings.private_key,
            ),
            discovery=DiscoveryConfig() if settings.discovery else None,
        )
        super().__init__(config)
        self.backend = backend if backend is not None else CubOSBackend(settings)
        self.services = Services(settings, self.backend)
        features = [
            CubStatus(self.services.backend),
            ProtocolExecution(self.services.backend, settings.poll_interval_s),
            RunResults(self.services.backend),
            RunRecovery(self.services),
            RunData(self.services),
            ErrorReporting(self.services),
            ControlSession(self.services),
            ApplianceState(self.services),
            InstrumentState(self.services),
        ]
        if settings.fault_injection:
            features.append(FaultInjection(self.services))
        for feature in features:
            if hasattr(feature, "journal") and not isinstance(feature, (RunRecovery, RunData, ErrorReporting,
                                                                        ControlSession, ApplianceState,
                                                                        InstrumentState, FaultInjection)):
                feature.journal = self.services.journal
            if isinstance(feature, ProtocolExecution):
                feature.control = self.services.control
            self.register(feature)
            self.services.feature_names.append(type(feature).__name__)

    def register(self, feature) -> None:
        # This deployment supports inbound connections only.
        if not isinstance(feature, ConnectionConfigurationService):
            super().register(feature)

    async def start(self) -> None:
        await super().start()
        await self.services.monitor.start()

    async def stop(self) -> None:
        try:
            await self.services.monitor.stop()
            await super().stop()
        finally:
            await self.backend.aclose()


def create_app(settings: Settings) -> CubOSConnector:
    return CubOSConnector(settings)
