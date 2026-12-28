"""Test the Smart Meter B-route config flow."""

from unittest.mock import AsyncMock, Mock

from momonga import (
    MomongaIOError,
    MomongaSkJoinFailure,
    MomongaSkScanFailure,
    MomongaTimeoutError,
)
import pytest
from pytest_homeassistant.common import get_schema_suggested_value

from homeassistant.components.route_b_smart_meter.const import DOMAIN, ENTRY_TITLE
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_DEVICE, CONF_ID, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import SerialPortSelector


@pytest.mark.parametrize(
    "device",
    [
        pytest.param("/dev/ttyUSB42", id="local serial port"),
        pytest.param("socket://192.0.2.1:8638", id="network serial URL"),
    ],
)
async def test_step_user_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_momonga: Mock,
    user_input: dict[str, str],
    device: str,
) -> None:
    """Test we get the form."""
    user_input = {**user_input, CONF_DEVICE: device}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    assert result["data_schema"] is not None
    assert isinstance(result["data_schema"].schema[CONF_DEVICE], SerialPortSelector)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ENTRY_TITLE
    assert result["data"] == user_input
    assert result["result"].unique_id == user_input[CONF_ID]
    mock_setup_entry.assert_called_once()
    mock_momonga.assert_called_once_with(
        dev=user_input[CONF_DEVICE],
        rbid=user_input[CONF_ID],
        pwd=user_input[CONF_PASSWORD],
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (MomongaIOError, "cannot_connect"),
        (MomongaSkJoinFailure, "invalid_auth"),
        (MomongaSkScanFailure, "cannot_connect"),
        (MomongaTimeoutError, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_step_user_form_errors(
    hass: HomeAssistant,
    error: Exception,
    message: str,
    mock_momonga: AsyncMock,
    user_input: dict[str, str],
) -> None:
    """Test we handle error."""
    result_init = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_momonga.side_effect = error
    result_configure = await hass.config_entries.flow.async_configure(
        result_init["flow_id"],
        user_input,
    )

    assert result_configure["type"] is FlowResultType.FORM
    assert result_configure["errors"] == {"base": message}
    data_schema = result_configure["data_schema"]
    assert data_schema is not None
    schema = data_schema.schema
    assert get_schema_suggested_value(schema, CONF_DEVICE) == user_input[CONF_DEVICE]
    assert get_schema_suggested_value(schema, CONF_ID) == user_input[CONF_ID]
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None
    await hass.async_block_till_done()
    mock_momonga.assert_called_once_with(
        dev=user_input[CONF_DEVICE],
        rbid=user_input[CONF_ID],
        pwd=user_input[CONF_PASSWORD],
    )

    mock_momonga.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result_configure["flow_id"],
        user_input,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ENTRY_TITLE
    assert result["data"] == user_input
