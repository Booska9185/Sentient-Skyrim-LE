"""Read-only Skyrim SKSE adapters using the shared observation payload shape."""

from __future__ import annotations

from typing import Any, Mapping

from .contracts import AdapterCapabilities
from .mwse import MWSEAdapter


class SKSEAdapter(MWSEAdapter):
    engine = "skse"
    adapter_name = "fallout3_adapters.skse"

    @property
    def capabilities(self) -> AdapterCapabilities:
        base = super().capabilities
        return AdapterCapabilities(
            engine=self.engine, adapter=self.adapter_name,
            observation_features=base.observation_features,
            event_types=base.event_types, action_capabilities=(),
        )


class SKSE64Adapter(SKSEAdapter):
    engine = "skse64"
    adapter_name = "fallout3_adapters.skse64"


def normalize_skse(payload: Mapping[str, Any], *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return SKSEAdapter().normalize_observation(payload, metadata=metadata)


def normalize_skse64(payload: Mapping[str, Any], *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return SKSE64Adapter().normalize_observation(payload, metadata=metadata)


__all__ = ["SKSEAdapter", "SKSE64Adapter", "normalize_skse", "normalize_skse64"]
