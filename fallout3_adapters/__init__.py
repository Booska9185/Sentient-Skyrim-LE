"""Thin read-only adapters; the FOSE plugin emits the MWSE payload shape, so MWSEAdapter normalizes it."""

from .contracts import (
    ADAPTER_VERSION,
    CONTRACT_NAME,
    CONTRACT_VERSION,
    EVENT_ENVELOPE_NAME,
    EVENT_ENVELOPE_VERSION,
    AdapterCapabilities,
    FutureActionInterface,
    ReadOnlyObservationInterface,
)
from .mwse import MWSEAdapter, normalize_mwse, normalize_mwse_event
from .skse import SKSEAdapter, SKSE64Adapter, normalize_skse, normalize_skse64
from .openmw import OpenMWAdapter, normalize_openmw, normalize_openmw_event

__all__ = [
    "ADAPTER_VERSION",
    "CONTRACT_NAME",
    "CONTRACT_VERSION",
    "EVENT_ENVELOPE_NAME",
    "EVENT_ENVELOPE_VERSION",
    "AdapterCapabilities",
    "FutureActionInterface",
    "ReadOnlyObservationInterface",
    "MWSEAdapter",
    "SKSEAdapter",
    "SKSE64Adapter",
    "OpenMWAdapter",
    "normalize_mwse",
    "normalize_mwse_event",
    "normalize_skse",
    "normalize_skse64",
    "normalize_openmw",
    "normalize_openmw_event",
]
