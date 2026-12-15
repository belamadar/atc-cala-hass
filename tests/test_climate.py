"""Climate entity tests for ATC Cala."""

from __future__ import annotations

import time

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

ENTITY_ID = "climate.living_room"


async def _setup(hass: HomeAssistant, mock_entry) -> None:
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()


async def test_entity_state(hass: HomeAssistant, mock_entry, patch_client):
    await _setup(hass, mock_entry)
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes["current_temperature"] == 20.6
    assert state.attributes["temperature"] == 21.0
    assert state.attributes["hvac_action"] == HVACAction.HEATING
    assert state.attributes["preset_mode"] == "comfort"
    # The Comfort range pyatccala accepts (12–30 °C).
    assert state.attributes["min_temp"] == 12
    assert state.attributes["max_temp"] == 30


async def test_set_temperature_writes_comfort(hass: HomeAssistant, mock_entry, patch_client):
    await _setup(hass, mock_entry)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 22.5},
        blocking=True,
    )
    assert ("TempComfort", "22.5") in patch_client.put_calls[-1][1]
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["temperature"] == 22.5


async def test_set_temperature_in_eco_writes_offset(
    hass: HomeAssistant, mock_entry, patch_client
):
    patch_client._radiator["IdModoActual"] = "E"
    await _setup(hass, mock_entry)
    # Comfort 21 - offset 3 = 18
    assert hass.states.get(ENTITY_ID).attributes["temperature"] == 18.0
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 19.5},
        blocking=True,
    )
    assert ("TempEco", "1.5") in patch_client.put_calls[-1][1]


async def test_set_preset_eco(hass: HomeAssistant, mock_entry, patch_client):
    await _setup(hass, mock_entry)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_PRESET_MODE: "eco"},
        blocking=True,
    )
    heaters, cambios = patch_client.put_calls[-1]
    assert ("IdModoActual", "E") in cambios
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).attributes["preset_mode"] == "eco"


async def test_turn_off(hass: HomeAssistant, mock_entry, patch_client):
    await _setup(hass, mock_entry)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )
    assert ("Encendido", "false") in patch_client.put_calls[-1][1]
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF


async def test_manual_preset(hass: HomeAssistant, mock_entry, patch_client):
    """The app's Manual mode starts for the default duration (24 h) at the last Manual setpoint."""
    await _setup(hass, mock_entry)
    assert "manual" in hass.states.get(ENTITY_ID).attributes["preset_modes"]
    assert "boost" not in hass.states.get(ENTITY_ID).attributes["preset_modes"]
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_PRESET_MODE: "manual"},
        blocking=True,
    )
    assert patch_client.boost_calls == [(12345, ["000C01234567890"], 22.0, 24 * 60)]
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["preset_mode"] == "manual"
    assert state.attributes["temperature"] == 22.0


async def test_leaving_manual_clears_forced_mode(
    hass: HomeAssistant, mock_entry, patch_client, freezer: FrozenDateTimeFactory
):
    await _setup(hass, mock_entry)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_PRESET_MODE: "manual"},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_PRESET_MODE: "eco"},
        blocking=True,
    )
    assert ("ModoForzado", "false") in patch_client.put_calls[-1][1]
    # Back-to-back refresh requests are debounced; let the second one run.
    freezer.tick(15)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).attributes["preset_mode"] == "eco"


async def test_no_deprecation_warnings(hass: HomeAssistant, mock_entry, caplog):
    """Core warns when an integration uses deprecated entity members (e.g. 2026.11's
    switch to native_* climate temperatures); none should mention this integration."""
    await _setup(hass, mock_entry)
    assert hass.states.get(ENTITY_ID).attributes["current_temperature"] == 20.6
    deprecations = [
        r.getMessage()
        for r in caplog.records
        if "atc_cala" in r.getMessage() and "deprecated" in r.getMessage()
    ]
    assert not deprecations


async def _call(hass: HomeAssistant, service: str, data: dict) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )


def _min_temp(hass: HomeAssistant) -> float:
    return hass.states.get(ENTITY_ID).attributes["min_temp"]


@pytest.mark.parametrize(
    ("radiator", "expected"),
    [
        ({"IdModoActual": "C"}, 12),
        # Eco: at most 4.5 °C below Comfort (21 °C in the fixture).
        ({"IdModoActual": "E"}, 16.5),
        ({"IdModoActual": "A"}, 7),
        # Schedule follows the current slot.
        ({"IdModoActual": "P", **{f"Programacion{d}": "E" * 48 for d in "LMXJVSD"}}, 16.5),
        ({"IdModoActual": "P", **{f"Programacion{d}": "C" * 48 for d in "LMXJVSD"}}, 12),
        # Manual mode takes 7 °C, whatever mode is underneath.
        ({"ModoForzado": True, "TiempoForzado": str(int(time.time()) + 3600)}, 7),
    ],
)
async def test_min_temp_follows_mode(
    hass: HomeAssistant, mock_entry, patch_client, radiator, expected
):
    patch_client._radiator.update(radiator)
    await _setup(hass, mock_entry)
    assert _min_temp(hass) == expected
    assert hass.states.get(ENTITY_ID).attributes["max_temp"] == 30


async def test_min_temp_updates_with_mode_and_comfort(
    hass: HomeAssistant, mock_entry, patch_client, freezer: FrozenDateTimeFactory
):
    await _setup(hass, mock_entry)
    assert _min_temp(hass) == 12

    async def _refresh() -> None:
        # Back-to-back refresh requests are debounced; let the pending one run.
        freezer.tick(15)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # A Comfort change made from Home Assistant moves the Eco limit with it.
    await _call(hass, SERVICE_SET_TEMPERATURE, {ATTR_TEMPERATURE: 18})
    await _call(hass, SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "eco"})
    await _refresh()
    assert _min_temp(hass) == 13.5

    # So does a Comfort change made elsewhere (e.g. in the app), on the next poll.
    patch_client._radiator["TempComfort"] = 20.0
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _min_temp(hass) == 15.5

    await _call(hass, SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "manual"})
    await _refresh()
    assert _min_temp(hass) == 7

    await _call(hass, SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "comfort"})
    await _refresh()
    assert _min_temp(hass) == 12


async def test_range_check_uses_current_min_temp(
    hass: HomeAssistant, mock_entry, patch_client
):
    """Home Assistant rejects targets below the current minimum before they reach the cloud."""
    await _setup(hass, mock_entry)
    calls = len(patch_client.put_calls)
    with pytest.raises(ServiceValidationError):
        await _call(hass, SERVICE_SET_TEMPERATURE, {ATTR_TEMPERATURE: 8})
    assert len(patch_client.put_calls) == calls

    await _call(hass, SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "manual"})
    await hass.async_block_till_done()
    await _call(hass, SERVICE_SET_TEMPERATURE, {ATTR_TEMPERATURE: 8})
    assert ("TempForzado", "8") in patch_client.put_calls[-1][1]
