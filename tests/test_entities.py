"""Entity platform tests (sensor / switch / number) for ``abb_terra_ac``."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from modbus_connection import ModbusConnectionError, ModbusExceptionError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.abb_terra_ac.api import AbbTerraAcDevice
from custom_components.abb_terra_ac.const import DOMAIN, ERROR_CODES, SOCKET_LOCK_STATES
from custom_components.abb_terra_ac.session_state import LastCommand
from tests.const import mock_config_entry_kwargs
from custom_components.abb_terra_ac.number import AbbTerraAcFallbackLimit
from custom_components.abb_terra_ac.button import AbbTerraAcStartChargingButton
from homeassistant.components.number import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from tests.helpers.modbus import (
    create_mock_modbus_unit,
    make_holding_registers_37,
)

_INIT_UNIT = "custom_components.abb_terra_ac.async_get_unit"

_EXPECTED_ENTITY_SUFFIXES = frozenset(
    {
        "charging_state",
        "charging_state_raw",
        "session_state",
        "last_command",
        "serial_number",
        "firmware_version",
        "error_code",
        "socket_lock_state",
        "active_power",
        "energy_delivered",
        "current_l1",
        "current_l2",
        "current_l3",
        "voltage_l1",
        "voltage_l2",
        "voltage_l3",
        "actual_current_limit",
        "start_charging",
        "stop_charging",
        "is_charging",
        "lock",
        "current_limit",
        "fallback_limit",
        "user_settable_max_current",
        "communication_timeout",
        "reduced_current",
    }
)


def _suffix(registry_entry: er.RegistryEntry, entry_id: str) -> str:
    prefix = f"{entry_id}_"
    if not registry_entry.unique_id.startswith(prefix):
        msg = f"unexpected unique_id {registry_entry.unique_id!r}"
        raise AssertionError(msg)
    return registry_entry.unique_id.removeprefix(prefix)


def _write_register_address_value(call) -> tuple[int, int]:
    """Normalize one ``write_register`` mock call (positional or keyword)."""
    if call.args and len(call.args) >= 2:
        return int(call.args[0]), int(call.args[1])
    return int(call.kwargs["address"]), int(call.kwargs["value"])


def _write_registers_address_values(call) -> tuple[int, list[int]]:
    """Normalize one ``write_registers`` mock call."""
    if call.args and len(call.args) >= 2:
        return int(call.args[0]), list(call.args[1])
    return int(call.kwargs["address"]), list(call.kwargs["values"])


def _entity_id_for(
    hass: HomeAssistant, config_entry_id: str, suffix: str
) -> str:
    """Resolve entity_id from config entry id and unique_id suffix."""
    registry = er.async_get(hass)
    prefix = f"{config_entry_id}_{suffix}"
    for e in er.async_entries_for_config_entry(registry, config_entry_id):
        if e.unique_id == prefix:
            return e.entity_id
    msg = f"No entity with unique_id {prefix!r}"
    raise AssertionError(msg)


def _with_identity_registers(registers: list[int], *, firmware_patch_bcd: int = 3) -> list[int]:
    """Populate serial number and firmware registers with deterministic values."""
    updated = list(registers)
    updated[0] = 0x4711
    updated[1] = 0x2A00
    updated[2] = 0x1224
    updated[3] = 0x3456
    updated[4] = 0x0102
    updated[5] = (firmware_patch_bcd << 8) & 0xFFFF
    return updated


async def _async_setup_with_registers(
    hass: HomeAssistant, registers: list[int]
) -> tuple[MockConfigEntry, object]:
    """Set up config entry with mocked Modbus returning ``registers``."""
    entry = MockConfigEntry(**mock_config_entry_kwargs())
    entry.add_to_hass(hass)
    unit = create_mock_modbus_unit(
        connect=True, read_error=False, registers=registers
    )
    with patch(_INIT_UNIT, return_value=unit):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, unit


async def test_entity_registry_matches_integration(hass: HomeAssistant) -> None:
    """Exactly the expected set of entities is created for one config entry."""
    registers = make_holding_registers_37()
    entry, _ = await _async_setup_with_registers(hass, registers)

    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    found = frozenset(_suffix(e, entry.entry_id) for e in entries)

    assert found == _EXPECTED_ENTITY_SUFFIXES
    assert len(entries) == len(_EXPECTED_ENTITY_SUFFIXES)

    by_suffix = {_suffix(e, entry.entry_id): e for e in entries}
    for suffix, ent in by_suffix.items():
        assert ent.platform == DOMAIN, suffix
        if suffix in ("start_charging", "stop_charging"):
            assert ent.domain == "button", suffix
        elif suffix in ("is_charging", "reduced_current"):
            assert ent.domain == "binary_sensor", suffix
        elif suffix == "lock":
            assert ent.domain == "switch", suffix
        elif suffix in ("current_limit", "fallback_limit", "communication_timeout"):
            assert ent.domain == "number", suffix
        else:
            assert ent.domain == "sensor", suffix


async def test_single_device_for_config_entry(hass: HomeAssistant) -> None:
    """Device registry contains one device tied to the config entry."""
    registers = make_holding_registers_37()
    entry, _ = await _async_setup_with_registers(hass, registers)

    dev_reg = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    assert len(devices) == 1
    assert devices[0].name == "ABB Terra AC Charger"


async def test_entities_use_has_entity_name(hass: HomeAssistant) -> None:
    """Entity registry names should omit the device prefix."""
    registers = make_holding_registers_37()
    entry, _ = await _async_setup_with_registers(hass, registers)

    raw_id = _entity_id_for(hass, entry.entry_id, "charging_state_raw")
    session_id = _entity_id_for(hass, entry.entry_id, "session_state")
    start_id = _entity_id_for(hass, entry.entry_id, "start_charging")
    current_limit_id = _entity_id_for(hass, entry.entry_id, "current_limit")

    assert hass.states.get(raw_id).attributes["friendly_name"] == "ABB Terra AC Charger Charging State (raw)"
    assert hass.states.get(session_id).attributes["friendly_name"] == "ABB Terra AC Charger Session State"
    assert hass.states.get(start_id).attributes["friendly_name"] == "ABB Terra AC Charger Start Charging"
    assert hass.states.get(current_limit_id).attributes["friendly_name"] == "ABB Terra AC Charger Charging Current Limit"


async def test_entities_use_expected_entity_categories(hass: HomeAssistant) -> None:
    """Diagnostic entities should be categorized for the UI."""
    registers = make_holding_registers_37()
    entry, _ = await _async_setup_with_registers(hass, registers)

    registry = er.async_get(hass)

    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "serial_number")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "firmware_version")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "error_code")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "charging_state_raw")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "last_command")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "user_settable_max_current")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "reduced_current")).entity_category == "diagnostic"
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "communication_timeout")).entity_category == "config"
    # Sliders stay regular controls on purpose (see CHANGELOG 0.3.0).
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "current_limit")).entity_category is None
    assert registry.async_get(_entity_id_for(hass, entry.entry_id, "fallback_limit")).entity_category is None


async def test_entities_use_expected_device_classes(hass: HomeAssistant) -> None:
    """Entities should expose appropriate Home Assistant device classes."""
    registers = make_holding_registers_37()
    entry, _ = await _async_setup_with_registers(hass, registers)

    last_command_id = _entity_id_for(hass, entry.entry_id, "last_command")
    error_code_id = _entity_id_for(hass, entry.entry_id, "error_code")
    socket_lock_id = _entity_id_for(hass, entry.entry_id, "socket_lock_state")
    active_power_id = _entity_id_for(hass, entry.entry_id, "active_power")
    energy_id = _entity_id_for(hass, entry.entry_id, "energy_delivered")
    current_id = _entity_id_for(hass, entry.entry_id, "current_l1")
    voltage_id = _entity_id_for(hass, entry.entry_id, "voltage_l1")
    actual_limit_id = _entity_id_for(hass, entry.entry_id, "actual_current_limit")
    lock_switch_id = _entity_id_for(hass, entry.entry_id, "lock")

    assert hass.states.get(last_command_id).attributes["device_class"] == "enum"
    assert hass.states.get(error_code_id).attributes["device_class"] == "enum"
    assert hass.states.get(socket_lock_id).attributes["device_class"] == "enum"
    assert hass.states.get(active_power_id).attributes["device_class"] == "power"
    assert hass.states.get(energy_id).attributes["device_class"] == "energy"
    assert hass.states.get(current_id).attributes["device_class"] == "current"
    assert hass.states.get(voltage_id).attributes["device_class"] == "voltage"
    assert hass.states.get(actual_limit_id).attributes["device_class"] == "current"
    assert hass.states.get(_entity_id_for(hass, entry.entry_id, "session_state")).attributes.get("device_class") == "enum"
    assert hass.states.get(lock_switch_id).attributes["device_class"] == "switch"


async def test_sensor_states_reflect_registers(hass: HomeAssistant) -> None:
    """Several sensors expose decoded Modbus values (enabled entities)."""
    registers = make_holding_registers_37(
        charging_state_nibble=4,
        socket_lock_raw_32=17,
        error_code=0,
        user_max_amps=16.0,
        charging_current_limit_amps=11.0,
        charging_l1_amps=10.0,
        charging_current_modbus_amps=11.0,
        fallback_limit=8,
        voltage_l1=230.0,
        active_power_wh=5000,
        energy_wh=12345,
    )
    entry, _ = await _async_setup_with_registers(hass, registers)

    raw_id = _entity_id_for(hass, entry.entry_id, "charging_state_raw")
    assert hass.states.get(raw_id).state == "4"
    session_id = _entity_id_for(hass, entry.entry_id, "session_state")
    assert hass.states.get(session_id).state == "active"

    err_id = _entity_id_for(hass, entry.entry_id, "error_code")
    assert hass.states.get(err_id).state == ERROR_CODES[0]

    lock_id = _entity_id_for(hass, entry.entry_id, "socket_lock_state")
    assert hass.states.get(lock_id).state == SOCKET_LOCK_STATES[17]

    lim_id = _entity_id_for(hass, entry.entry_id, "actual_current_limit")
    assert float(hass.states.get(lim_id).state) == pytest.approx(11.0)

    cur1_id = _entity_id_for(hass, entry.entry_id, "current_l1")
    assert float(hass.states.get(cur1_id).state) == pytest.approx(10.0)

    v1_id = _entity_id_for(hass, entry.entry_id, "voltage_l1")
    assert float(hass.states.get(v1_id).state) == pytest.approx(230.0)

    p_id = _entity_id_for(hass, entry.entry_id, "active_power")
    assert float(hass.states.get(p_id).state) == pytest.approx(5000.0)

    e_id = _entity_id_for(hass, entry.entry_id, "energy_delivered")
    assert float(hass.states.get(e_id).state) == pytest.approx(12345.0)

    is_charging_id = _entity_id_for(hass, entry.entry_id, "is_charging")
    assert hass.states.get(is_charging_id).state == "on"


async def test_button_start_charging_writes_modbus(hass: HomeAssistant) -> None:
    """Start charging button issues Modbus write to register 4105h (value 0)."""
    registers = make_holding_registers_37(charging_state_nibble=0)
    entry, unit = await _async_setup_with_registers(hass, registers)

    entity_id = _entity_id_for(hass, entry.entry_id, "start_charging")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert unit.write_register.await_count >= 1
    match = [
        _write_register_address_value(c)
        for c in unit.write_register.await_args_list
        if _write_register_address_value(c) == (16645, 0)
    ]
    assert match


async def test_button_stop_charging_writes_modbus(hass: HomeAssistant) -> None:
    """Stop charging button issues Modbus write to register 4105h (value 1)."""
    registers = make_holding_registers_37(charging_state_nibble=4)
    entry, unit = await _async_setup_with_registers(hass, registers)

    entity_id = _entity_id_for(hass, entry.entry_id, "stop_charging")

    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert unit.write_register.await_count >= 1
    match = [
        _write_register_address_value(c)
        for c in unit.write_register.await_args_list
        if _write_register_address_value(c) == (16645, 1)
    ]
    assert match


async def test_switch_lock_turn_on_and_turn_off_write_modbus(hass: HomeAssistant) -> None:
    """Cable lock switch maps on/off to the expected Modbus register."""
    registers = make_holding_registers_37(socket_lock_raw_32=1)
    entry, unit = await _async_setup_with_registers(hass, registers)

    entity_id = _entity_id_for(hass, entry.entry_id, "lock")
    assert hass.states.get(entity_id).state == "off"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    writes = {
        _write_register_address_value(c)
        for c in unit.write_register.await_args_list
    }
    assert (16643, 1) in writes
    assert (16643, 0) in writes


async def test_number_charging_limit_set_value_writes_registers(hass: HomeAssistant) -> None:
    """Charging current limit number uses 32-bit write to 4100h."""
    registers = make_holding_registers_37(
        user_max_amps=32.0,
        charging_current_modbus_amps=16.0,
    )
    entry, unit = await _async_setup_with_registers(hass, registers)

    entity_id = _entity_id_for(hass, entry.entry_id, "current_limit")

    await hass.services.async_call(
        "number",
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 15.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert unit.write_registers.await_count >= 1
    found = False
    for c in unit.write_registers.await_args_list:
        addr, vals = _write_registers_address_values(c)
        if addr == 16640 and vals == [0, 15000]:
            found = True
            break
    assert found


async def test_number_fallback_set_value_writes_register(hass: HomeAssistant) -> None:
    """Fallback limit number writes single register 4111h."""
    registers = make_holding_registers_37(user_max_amps=32.0, fallback_limit=6)
    entry, unit = await _async_setup_with_registers(hass, registers)

    entity_id = _entity_id_for(hass, entry.entry_id, "fallback_limit")

    await hass.services.async_call(
        "number",
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 9.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert unit.write_register.await_count >= 1
    match = [
        _write_register_address_value(c)
        for c in unit.write_register.await_args_list
        if _write_register_address_value(c) == (16649, 9)
    ]
    assert match


async def test_number_entities_use_dynamic_max_value(hass: HomeAssistant) -> None:
    """Number entities derive their max value from user_settable_max_current."""
    registers = make_holding_registers_37(user_max_amps=20.0)
    entry, _ = await _async_setup_with_registers(hass, registers)

    current_limit_id = _entity_id_for(hass, entry.entry_id, "current_limit")
    fallback_limit_id = _entity_id_for(hass, entry.entry_id, "fallback_limit")

    assert float(hass.states.get(current_limit_id).attributes["max"]) == pytest.approx(20.0)
    assert float(hass.states.get(fallback_limit_id).attributes["max"]) == pytest.approx(20.0)


async def test_disabled_identity_sensors_can_be_enabled_and_updated(
    hass: HomeAssistant,
) -> None:
    """Default-disabled serial/firmware sensors can be enabled and refreshed."""
    initial_registers = _with_identity_registers(make_holding_registers_37(), firmware_patch_bcd=3)
    updated_registers = _with_identity_registers(make_holding_registers_37(), firmware_patch_bcd=4)
    entry, unit = await _async_setup_with_registers(hass, initial_registers)

    serial_id = _entity_id_for(hass, entry.entry_id, "serial_number")
    firmware_id = _entity_id_for(hass, entry.entry_id, "firmware_version")
    registry = er.async_get(hass)

    assert hass.states.get(serial_id) is None
    assert hass.states.get(firmware_id) is None
    assert registry.async_get(serial_id).disabled_by is not None
    assert registry.async_get(firmware_id).disabled_by is not None

    registry.async_update_entity(serial_id, disabled_by=None)
    registry.async_update_entity(firmware_id, disabled_by=None)
    await hass.async_block_till_done()

    assert hass.states.get(serial_id) is None
    assert hass.states.get(firmware_id) is None

    with patch(_INIT_UNIT, return_value=unit):
        assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(serial_id).state == "TACW11-42-1224-G3456"
    assert hass.states.get(firmware_id).state == "v1.2.3"

    unit.read_holding_registers.return_value = updated_registers
    with patch(_INIT_UNIT, return_value=unit):
        assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(serial_id).state == "TACW11-42-1224-G3456"
    assert hass.states.get(firmware_id).state == "v1.2.4"


async def test_coordinator_restores_invalid_fallback_limit(hass: HomeAssistant) -> None:
    """Invalid fallback limit is restored to the last known valid value."""
    valid_registers = make_holding_registers_37(
        user_max_amps=16.0,
        fallback_limit=10,
    )
    invalid_registers = make_holding_registers_37(
        user_max_amps=16.0,
        fallback_limit=32,
    )
    entry, unit = await _async_setup_with_registers(hass, valid_registers)

    coordinator = entry.runtime_data.coordinator
    assert coordinator.data["fallback_limit"] == 10

    unit.read_holding_registers.side_effect = [
        list(invalid_registers),
    ]
    updated_data = await coordinator._async_update_data()
    coordinator.async_set_updated_data(updated_data)
    await hass.async_block_till_done()

    writes = {
        _write_register_address_value(c)
        for c in unit.write_register.await_args_list
    }
    assert (16649, 10) in writes
    # Still the charger's value until a later poll confirms the restore.
    assert coordinator.data["fallback_limit"] == 32


async def test_coordinator_restores_invalid_current_limit(hass: HomeAssistant) -> None:
    """Invalid charging current limit is restored to the last known valid value."""
    valid_registers = make_holding_registers_37(
        user_max_amps=16.0,
        charging_current_modbus_amps=12.0,
    )
    invalid_registers = make_holding_registers_37(
        user_max_amps=16.0,
        charging_current_modbus_amps=32.0,
    )
    entry, unit = await _async_setup_with_registers(hass, valid_registers)

    coordinator = entry.runtime_data.coordinator
    assert coordinator.data["charging_current_limit_modbus"] == 12

    unit.read_holding_registers.side_effect = [
        list(invalid_registers),
    ]
    updated_data = await coordinator._async_update_data()
    coordinator.async_set_updated_data(updated_data)
    await hass.async_block_till_done()

    found = False
    for c in unit.write_registers.await_args_list:
        addr, vals = _write_registers_address_values(c)
        if addr == 16640 and vals == [0, 12000]:
            found = True
            break
    assert found


def _coordinator_stub(data: dict) -> MagicMock:
    coordinator = MagicMock()
    coordinator.data = data
    coordinator.last_command = "none"
    coordinator.async_request_refresh = AsyncMock()
    return coordinator


async def test_button_write_exception_raises_translated_error() -> None:
    """Unreachable charger raises the translated ``charger_unavailable`` error."""
    entry = MockConfigEntry(**mock_config_entry_kwargs())
    coordinator = _coordinator_stub({"charging_state": 0})
    device = MagicMock(spec=AbbTerraAcDevice)
    device.async_start_session = AsyncMock(side_effect=ModbusConnectionError("down"))

    entity = AbbTerraAcStartChargingButton(coordinator, entry, device)

    with pytest.raises(HomeAssistantError) as err:
        await entity.async_press()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "charger_unavailable"


async def test_button_unexpected_exception_raises_translated_error() -> None:
    """Any non-Modbus failure is reported as the charger being unavailable."""
    entry = MockConfigEntry(**mock_config_entry_kwargs())
    coordinator = _coordinator_stub({"charging_state": 0})
    device = MagicMock(spec=AbbTerraAcDevice)
    device.async_start_session = AsyncMock(side_effect=RuntimeError("boom"))

    entity = AbbTerraAcStartChargingButton(coordinator, entry, device)

    with pytest.raises(HomeAssistantError) as err:
        await entity.async_press()

    assert err.value.translation_key == "charger_unavailable"


async def test_number_write_error_result_raises_translated_error() -> None:
    """A Modbus exception response raises the translated ``write_failed`` error."""
    entry = MockConfigEntry(**mock_config_entry_kwargs())
    coordinator = _coordinator_stub({"fallback_limit": 0, "user_settable_max_current": 16})
    device = MagicMock(spec=AbbTerraAcDevice)
    device.async_set_fallback_limit = AsyncMock(side_effect=ModbusExceptionError(4))

    entity = AbbTerraAcFallbackLimit(coordinator, entry, device)

    with pytest.raises(HomeAssistantError) as err:
        await entity.async_set_native_value(8)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "write_failed"


async def test_session_state_paused_by_command_after_stop_and_state_five(
    hass: HomeAssistant,
) -> None:
    """With last_command stop and raw state 5, session_state is paused_by_command."""
    registers = make_holding_registers_37(
        charging_state_nibble=4,
        charging_current_modbus_amps=16.0,
        socket_lock_raw_32=273,
    )
    entry, _ = await _async_setup_with_registers(hass, registers)
    coordinator = entry.runtime_data.coordinator
    coordinator.last_command = LastCommand.STOP
    new_data = dict(coordinator.data)
    new_data["charging_state"] = 5
    new_data["charging_current_limit_modbus"] = 16.0
    coordinator.async_set_updated_data(new_data)
    await hass.async_block_till_done()

    session_id = _entity_id_for(hass, entry.entry_id, "session_state")
    assert hass.states.get(session_id).state == "paused_by_command"
