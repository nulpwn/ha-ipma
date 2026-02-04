"""Support for IPMA sensors."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass
import logging
from typing import Any

from pyipma.api import IPMA_API
from pyipma.location import Location
from pyipma.rcm import RCM
from pyipma.uv import UV

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import Throttle

from . import IpmaConfigEntry
from .const import MIN_TIME_BETWEEN_UPDATES
from .entity import IPMADevice

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class IPMASensorEntityDescription(SensorEntityDescription):
    """Describes a IPMA sensor entity."""

    value_fn: Callable[
        [Location, IPMA_API], Coroutine[Location, IPMA_API, tuple[Any, dict[str, Any]]]
    ]


async def async_retrieve_rcm(
    location: Location, api: IPMA_API
) -> tuple[int, dict[str, Any]] | tuple[None, dict[str, Any]]:
    """Retrieve RCM."""
    fire_risk: RCM = await location.fire_risk(api)
    if fire_risk:
        return fire_risk.rcm, {}
    return None, {}


async def async_retrieve_uvi(
    location: Location, api: IPMA_API
) -> tuple[int, dict[str, Any]] | tuple[None, dict[str, Any]]:
    """Retrieve UV."""
    uv_risk: UV = await location.uv_risk(api)
    if uv_risk:
        return round(uv_risk.iUv), {}
    return None, {}


async def async_retrieve_warning(
    location: Location, api: IPMA_API
) -> tuple[Any, dict[str, Any]]:
    """Retrieve Warning with multi-warning tracking and filtering."""
    
    # Define monitored warning types (types we care about)
    MONITORED_TYPES = ["Vento", "Precipitação", "Neve", "Trovoada"]
    
    # Severity levels mapping
    SEVERITY_ORDER = {"green": 0, "yellow": 1, "orange": 2, "red": 3}
    
    # Icon mapping based on max severity
    ICON_MAP = {
        "green": "mdi:shield-check",
        "yellow": "mdi:alert",
        "orange": "mdi:alert-circle",
        "red": "mdi:alert-octagon"
    }
    
    # Fetch all warnings
    all_warnings = await location.warnings(api)
    
    # Filter warnings: only monitored types and exclude green level
    filtered_warnings = [
        w for w in all_warnings 
        if w.awarenessTypeName in MONITORED_TYPES 
        and w.awarenessLevelID != "green"
    ]
    
    # If no monitored warnings, return default state
    if not filtered_warnings:
        return "green", {
            "warnings": [],
            "has_vento": False,
            "has_precipitacao": False,
            "has_neve": False,
            "has_trovoada": False,
            "any_yellow_or_higher": False,
            "any_orange_or_higher": False,
            "any_red": False,
            "max_level": "green",
            "monitored_types": MONITORED_TYPES,
            "icon": ICON_MAP["green"]
        }
    
    # Sort warnings by severity (highest first) then by start time
    filtered_warnings.sort(
        key=lambda w: (
            -SEVERITY_ORDER.get(w.awarenessLevelID, 0),
            w.startTime if hasattr(w, 'startTime') else ""
        )
    )
    
    # Build warnings list for attribute
    warnings_list = [
        {
            "type": w.awarenessTypeName,
            "level": w.awarenessLevelID,
            "start": str(w.startTime) if hasattr(w, 'startTime') else None,
            "end": str(w.endTime) if hasattr(w, 'endTime') else None,
            "text": str(w.text) if hasattr(w, 'text') else None
        }
        for w in filtered_warnings
    ]
    
    # Check which types are present
    warning_types = {w.awarenessTypeName for w in filtered_warnings}
    has_vento = "Vento" in warning_types
    has_precipitacao = "Precipitação" in warning_types
    has_neve = "Neve" in warning_types
    has_trovoada = "Trovoada" in warning_types
    
    # Check severity levels
    warning_levels = {w.awarenessLevelID for w in filtered_warnings}
    any_yellow = "yellow" in warning_levels
    any_orange = "orange" in warning_levels
    any_red = "red" in warning_levels
    
    # Determine max severity level
    max_severity = max(
        (SEVERITY_ORDER.get(w.awarenessLevelID, 0) for w in filtered_warnings),
        default=0
    )
    max_level = next(
        (level for level, order in SEVERITY_ORDER.items() if order == max_severity),
        "green"
    )
    
    # Get the most severe warning for backward compatibility attributes
    most_severe = filtered_warnings[0]
    most_severe_dict = {k: str(v) for k, v in asdict(most_severe).items()}
    
    # Build complete attributes
    attributes = {
        **most_severe_dict,  # Include all attributes from most severe warning
        "warnings": warnings_list,
        "has_vento": has_vento,
        "has_precipitacao": has_precipitacao,
        "has_neve": has_neve,
        "has_trovoada": has_trovoada,
        "any_yellow_or_higher": any_yellow or any_orange or any_red,
        "any_orange_or_higher": any_orange or any_red,
        "any_red": any_red,
        "max_level": max_level,
        "monitored_types": MONITORED_TYPES,
        "icon": ICON_MAP[max_level]
    }
    
    # State is the most severe level ID
    return most_severe.awarenessLevelID, attributes


SENSOR_TYPES: tuple[IPMASensorEntityDescription, ...] = (
    IPMASensorEntityDescription(
        key="rcm",
        translation_key="fire_risk",
        value_fn=async_retrieve_rcm,
    ),
    IPMASensorEntityDescription(
        key="uvi",
        translation_key="uv_index",
        value_fn=async_retrieve_uvi,
    ),
    IPMASensorEntityDescription(
        key="alert",
        translation_key="weather_alert",
        value_fn=async_retrieve_warning,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IpmaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the IPMA sensor platform."""
    location = entry.runtime_data.location
    api = entry.runtime_data.api

    entities = [IPMASensor(api, location, description) for description in SENSOR_TYPES]

    async_add_entities(entities, True)


class IPMASensor(SensorEntity, IPMADevice):
    """Representation of an IPMA sensor."""

    entity_description: IPMASensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        api: IPMA_API,
        location: Location,
        description: IPMASensorEntityDescription,
    ) -> None:
        """Initialize the IPMA Sensor."""
        IPMADevice.__init__(self, api, location)
        self.entity_description = description
        self._attr_unique_id = f"{self._location.station_latitude}, {self._location.station_longitude}, {self.entity_description.key}"

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def async_update(self) -> None:
        """Update sensors."""
        async with asyncio.timeout(10):
            state, attrs = await self.entity_description.value_fn(
                self._location, self._api
            )
            self._attr_native_value = state
            self._attr_extra_state_attributes = attrs
            
            # Set icon for weather alert sensor
            if self.entity_description.key == "alert" and "icon" in attrs:
                self._attr_icon = attrs["icon"]
