"""Mock telemetry adapter: collectors, sources, collection control, artifact export."""

from __future__ import annotations

from cyberrange.adapters.contract import Call, TelemetryAdapter
from cyberrange.adapters.errors import AdapterRejectedError, ErrorCode
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.model import ArtifactRef, ProviderResource, WorkloadContext
from cyberrange.domain import canonical_hash

SOURCE_KINDS = ("syslog", "endpoint", "flow", "pcap")


class MockTelemetryAdapter(MockAdapter, TelemetryAdapter):
    KINDS = ("telemetry_source", "collector")

    def do_telemetry_collector_attach(self, call: Call) -> None:
        self.create(call, kind="collector", attributes={"sessions": 0})

    def do_telemetry_source_configure(self, call: Call) -> None:
        collector = self.resolve(call, ("collector",), name=call.typed_param("collector", str))
        kind = call.typed_param("kind", str)
        if kind not in SOURCE_KINDS:
            raise AdapterRejectedError(
                f"source kind must be one of {', '.join(SOURCE_KINDS)}",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        attrs: dict[str, object] = {"source_kind": kind}
        for name in ("node", "segment"):
            value = call.param(name, None)
            if value is None:
                continue
            owned = [r for r in self.mock.inventory(call.reservation_id) if r.name == value]
            if not owned:
                raise AdapterRejectedError(
                    f"{name} {value!r} is not part of this reservation",
                    code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            attrs[name] = value
        for name in ("filter", "correlation"):
            if call.param(name, None) is not None:
                attrs[name] = call.param(name)
        self.create(
            call,
            kind="telemetry_source",
            parent_id=collector.id,
            attributes=attrs,
        )

    def _collector(self, call: Call) -> ProviderResource:
        return self.resolve(call, ("collector",))

    def do_telemetry_collection_start(self, call: Call) -> None:
        collector = self._collector(call)
        if collector.attributes.get("start_idempotency_key") == call.key:
            # A retry of a start that already happened (e.g. after a lost answer).
            self.update(call, collector, running=True)
            return
        sessions = collector.attributes.get("sessions", 0)
        self.update(
            call,
            collector,
            running=True,
            attributes={"sessions": sessions + 1, "start_idempotency_key": call.key},
        )

    def do_telemetry_collection_pause(self, call: Call) -> None:
        self.update(call, self._collector(call), running=False)

    def do_telemetry_collection_stop(self, call: Call) -> None:
        """Absent-tolerant like ``delete``; ownership is still enforced by ``update``."""
        collector = self.find(call, ("collector",))
        if collector is None:
            call.outputs["already_absent"] = True
            return
        self.update(call, collector, running=False)

    def _artifacts_of(self, collector: ProviderResource) -> list[ArtifactRef]:
        out = []
        sessions = collector.attributes.get("sessions", 0)
        for source in self.mock.children(collector.id):
            record = {
                "collector": collector.id,
                "source": source.id,
                "kind": source.attributes["source_kind"],
                "sessions": sessions,
            }
            out.append(
                ArtifactRef(
                    name=f"{collector.name}.{source.name}",
                    kind=source.attributes["source_kind"],
                    content_hash=canonical_hash(record),
                    size_bytes=1024 * sessions,
                    locator=f"mock://{self.site}/{collector.reservation_id}/"
                    f"{collector.name}/{source.name}",
                    source=collector.name,
                )
            )
        return out

    def do_telemetry_artifacts_export(self, call: Call) -> None:
        collector = self.find(call, ("collector",))
        if collector is None:
            # Nothing was collected: succeed with no artifacts (never synthesize one), so
            # the evidence layer sees an empty export (invariant 5).
            call.outputs["already_absent"] = True
            return
        call.artifacts.extend(self._artifacts_of(self.resolve(call, ("collector",))))

    def do_telemetry_source_remove(self, call: Call) -> None:
        found = self.find(call, ("telemetry_source",))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [found])

    def do_telemetry_collector_detach(self, call: Call) -> None:
        found = self.find(call, ("collector",))
        if found is None:
            call.outputs["already_absent"] = True
            return
        call.artifacts.extend(self._artifacts_of(found))  # export before removing
        self.destroy(call, [found])

    def artifacts(self, context: WorkloadContext) -> tuple[ArtifactRef, ...]:
        out: list[ArtifactRef] = []
        for collector in self.mock.inventory(context.reservation_id, kinds=("collector",)):
            out.extend(self._artifacts_of(collector))
        return tuple(out)
