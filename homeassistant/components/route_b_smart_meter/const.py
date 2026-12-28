"""Constants for the Smart Meter B Route integration."""

from datetime import timedelta

DOMAIN = "route_b_smart_meter"
ENTRY_TITLE = "Route B Smart Meter"
DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)
# Seconds to wait before momonga rebuilds a lost session during a poll
REOPEN_DELAYS = (10,)
# Scan and join attempts per session; the library default of 3 is often too few
CONNECT_RETRIES = 10

ATTR_API_INSTANTANEOUS_POWER = "instantaneous_power"
ATTR_API_TOTAL_CONSUMPTION = "total_consumption"
ATTR_API_INSTANTANEOUS_CURRENT_T_PHASE = "instantaneous_current_t_phase"
ATTR_API_INSTANTANEOUS_CURRENT_R_PHASE = "instantaneous_current_r_phase"
ATTR_API_TOTAL_RETURN = "total_return"
ATTR_API_FIXED_TIME_CONSUMPTION = "fixed_time_consumption"
ATTR_API_FIXED_TIME_RETURN = "fixed_time_return"
ATTR_API_FIXED_TIME_ENERGY_TIMESTAMP = "fixed_time_energy_timestamp"
ATTR_API_FAULT_STATUS = "fault_status"
ATTR_API_LINK_QUALITY = "link_quality"
ATTR_API_SIGNAL_STRENGTH = "signal_strength"
