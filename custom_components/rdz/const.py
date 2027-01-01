"""Constants for the RDZ integration."""

from typing import Final

DOMAIN: Final = "rdz"
MANUFACTURER: Final = "RDZ"

# Connection, in the config entry data
CONF_PROTOCOL: Final = "protocol"
CONF_UNIT_ID: Final = "unit_id"
CONF_BAUDRATE: Final = "baudrate"
CONF_BLOCK_SIZE: Final = "block_size"

PROTOCOL_AUTO: Final = "auto"
PROTOCOL_TCP: Final = "tcp"
PROTOCOL_RTU_TCP: Final = "rtu_tcp"
PROTOCOL_SERIAL: Final = "serial"

DEFAULT_PORT: Final = 502
DEFAULT_UNIT_ID: Final = 1
DEFAULT_BAUDRATE: Final = 19200

# Settings, in the config entry options
CONF_SYSTEMS: Final = "systems"
CONF_AIR_UNITS: Final = "air_units"
CONF_ADVANCED: Final = "advanced"
CONF_RESYNC_MINUTES: Final = "resync_minutes"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_TEMPERATURE_STEP: Final = "temperature_step"

DEFAULT_RESYNC_MINUTES: Final = 60
DEFAULT_SCAN_INTERVAL: Final = 30
DEFAULT_TEMPERATURE_STEP: Final = "0.5"

# The schedule helpers the integration creates
SCHEDULE_RENEWAL: Final = "renewal"
SCHEDULE_DEHUMIDIFICATION: Final = "dehumidification"

# Zones, one config subentry each
SUBENTRY_ZONE: Final = "zone"
CONF_ZONE: Final = "zone"
CONF_ZONES: Final = "zones"
CONF_FEATURES: Final = "features"

FEATURE_HEATING: Final = "heating"
FEATURE_COOLING: Final = "cooling"
FEATURE_DEHUMIDIFICATION: Final = "dehumidification"
FEATURE_HUMIDITY: Final = "humidity"
FEATURES: Final = (
    FEATURE_HEATING,
    FEATURE_COOLING,
    FEATURE_DEHUMIDIFICATION,
    FEATURE_HUMIDITY,
)

# What can be set from Home Assistant
MIN_HEATING: Final = 12.0
MIN_COOLING: Final = 14.0
MAX_TEMPERATURE: Final = 30.0
MIN_HUMIDITY: Final = 40
MAX_HUMIDITY: Final = 80
