"""Set up and poll the SolarEdge V2 test sensor."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    ApiError, AuthError, PermissionError, RateLimitError, get_current_power,
    get_daily_balance, get_devices, get_energy, get_power_flow, get_site_status,
    get_today, get_tokens,
)

LOGGER = logging.getLogger(__name__)


# Free plan: 2,000 credits a month, one per call. Polling only while the sun is up,
# one call per poll, keeps a June day (~17 h light) near 60 calls.
POLL_INTERVAL = timedelta(minutes=20)
BALANCE_INTERVAL = timedelta(hours=6)


async def async_setup_entry(hass, entry):
    """Start a coordinator for the test entry."""
    session = async_get_clientsession(hass)
    slow_data = {}
    bases = {}
    base_date = None
    next_balance = datetime.min.replace(tzinfo=UTC)
    inventory_enabled = entry.data.get("device_inventory", False)
    flow_supported = True

    async def optional(reading):
        try:
            return await reading
        except (AuthError, RateLimitError):
            raise
        except ApiError as err:
            LOGGER.debug("Optional SolarEdge reading unavailable: %s", err)
            return None

    async def update():
        nonlocal slow_data, bases, base_date, next_balance, flow_supported
        previous = coordinator.data
        sun = hass.states.get("sun.sun")
        if previous is not None and sun is not None and sun.state == "below_horizon":
            # No production at night: spend no credits, report zero power.
            return {**previous, "fresh_site_power": 0, "flow_solar_power": 0}
        data = entry.data
        try:
            if datetime.now(UTC).timestamp() >= data["expires_at"] - 60:
                tokens = await get_tokens(
                    session, data, "refresh_token", refresh_token=data["refresh_token"]
                )
                data = {**data, **tokens}
                hass.config_entries.async_update_entry(entry, data=data)
            now = dt_util.now()
            today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            if base_date != today.date():
                # Totals up to midnight change once a day; today's part comes from get_today.
                month = today.replace(day=1)
                year = month.replace(month=1)
                lifetime_base, month_base, year_base = await asyncio.gather(
                    get_energy(session, data, end=today),
                    # asyncio.sleep(0, 0) yields 0: nothing produced this month/year before today.
                    optional(get_energy(session, data, month.isoformat(), today)) if month < today else asyncio.sleep(0, 0),
                    optional(get_energy(session, data, year.isoformat(), today)) if year < today else asyncio.sleep(0, 0),
                )
                bases = {"lifetime_energy": lifetime_base, "energy_this_month": month_base, "energy_this_year": year_base}
                slow_data["site_status"] = await optional(get_site_status(session, data))
                if inventory_enabled:
                    slow_data["devices"] = await optional(get_devices(session, data))
                base_date = today.date()
            if datetime.now(UTC) >= next_balance:
                balance = await optional(get_daily_balance(session, data, today.isoformat()))
                slow_data.update(balance or {})
                next_balance = datetime.now(UTC) + BALANCE_INTERVAL
            today_wh, power = await get_today(session, data, today)
            readings = {**slow_data, "energy_today": today_wh, "current_power": power}
            for key, base in bases.items():
                readings[key] = None if base is None else base + today_wh
            if previous and previous.get("lifetime_energy") is not None:
                # A revised quarter-hour must never look like a meter reset.
                readings["lifetime_energy"] = max(readings["lifetime_energy"], previous["lifetime_energy"])
            sample_at = datetime.fromisoformat(power[1]) if power is not None else None
            if sample_at is not None and now - timedelta(hours=2) <= sample_at <= now:
                readings["fresh_site_power"] = power[0]
                readings["flow_solar_power"] = power[0]
            if inventory_enabled:
                active = [
                    serial for serial, device in (slow_data.get("devices") or {}).items()
                    if device["type"] == "INVERTER" and device.get("active") is True
                ]
                readings["inverter_power"] = {
                    serial: await optional(get_current_power(session, data, serial))
                    for serial in active
                }
                if flow_supported:
                    try:
                        readings.update(await get_power_flow(session, data))
                    except PermissionError:
                        flow_supported = False
                    except (AuthError, RateLimitError):
                        raise
                    except ApiError as err:
                        LOGGER.debug("SolarEdge power flow unavailable: %s", err)
            return readings
        except AuthError:
            raise ConfigEntryAuthFailed("SolarEdge authorization expired or was rejected") from None
        except RateLimitError as err:
            raise UpdateFailed(str(err), retry_after=err.retry_after) from None
        except ApiError as err:
            raise UpdateFailed(str(err)) from None

    coordinator = DataUpdateCoordinator(
        hass, LOGGER, config_entry=entry, name="SolarEdge V2",
        update_method=update, update_interval=POLL_INTERVAL,
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    return True


async def async_unload_entry(hass, entry):
    """Unload the test sensor."""
    return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
