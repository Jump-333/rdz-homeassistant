# RDZ for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![Validate](https://github.com/Jump-333/rdz-homeassistant/actions/workflows/validate.yml/badge.svg)](https://github.com/Jump-333/rdz-homeassistant/actions/workflows/validate.yml)

**English** · [Italiano](README.it.md)

Control a radiant heating and cooling system run by an **RDZ Wi** control unit from Home Assistant: thermostats, dehumidification, air renewal, alarms and weekly schedules.

- **Local.** It talks Modbus to the control unit, with no cloud and no account.
- **No YAML.** The setup finds the zones that have a probe, and you give them a name.
- **Keeps the settings.** If the control unit loses its values, they are put back.
- **Explains problems.** A built-in diagnosis says what is wrong and what to do.

> [!NOTE]
> This is an independent project, not made or supported by RDZ. This first version was tried on one real system, in winter and over the network. Cooling, dehumidification and the USB adapter have only been tried on a simulator.

## Requirements

| What | Details |
|---|---|
| Home Assistant | 2026.12 or later |
| Control unit | RDZ Wi with the **Kit WI-MB** Modbus card. The card does not support the `.net` versions |
| Converter | RS485 to LAN (Modbus TCP or transparent) or RS485 to USB |

In the technical menu of the control unit, supervisor **S1** has to use the `ModBus Ext` protocol. Note its ID (`Num. identif.`, 1 by default) and its speed (`Vel.`, 19200 by default).

## Installation

### With HACS

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Jump-333&repository=rdz-homeassistant&category=integration)

1. Press the button above. Or, in HACS, open the three-dot menu, choose *Custom repositories* and add `https://github.com/Jump-333/rdz-homeassistant` as an *Integration*.
2. Download **RDZ**.
3. Restart Home Assistant.

### By hand

Copy `custom_components/rdz` to `/config/custom_components/rdz` and restart Home Assistant.

## Setup

[![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=rdz)

If the control unit is already in the `modbus:` section of your YAML, remove it and restart first: the two would undo each other's changes.

1. Press the button above, or go to *Settings > Devices & services > Add integration* and choose **RDZ**.
2. Choose network or serial port, and enter the connection. The network protocol is found automatically.
3. Check the zones that were found and name them. The current temperatures help to tell them apart.
4. Choose what each zone does: heating, cooling, dehumidification, humidity.
5. Confirm how many systems and air handling units there are. Enter 0 units if there is no air renewal.

Temperatures, zones and hours are taken from the control unit as they are, so adding the integration changes nothing in the house.

## Read this first: Home Assistant is in charge

The values of Home Assistant are the ones that count. **What is changed on the RDZ panel is put back** at the next check, season and system on/off included.

- Once an hour the values are compared, and the different ones are corrected. The interval can be changed in the options.
- Everything is sent again when Home Assistant or the control unit restarts, when the season changes and when *Connection* is switched on.

> [!IMPORTANT]
> Before somebody works on the control unit, switch **Connection** off. Home Assistant keeps reading and writes nothing. Switching it back on sends all the values of Home Assistant.

## Schedules

Air renewal and dehumidification follow two ordinary Home Assistant **schedules**. The integration creates them with the hours the control unit already has. Open them from the page of the RDZ device and edit them in the weekly editor.

- They apply all year.
- They are written to the control unit, which follows them even when Home Assistant is off.
- A day can have up to 3 blocks, in steps of 15 minutes.
- A deleted schedule is created again with its last hours. Removing the integration removes both.

## Entities

### Control unit

| Entity | Type | What it does |
|---|---|---|
| Connection | `switch` | Off: nothing is written to the control unit |
| System | `switch` | Turns the whole system on and off |
| Season | `select` | Winter or summer |
| Air renewal | `switch` | On: follows the schedule. Off: stopped, boost included |
| Boost | `switch` | Air renewal always on, until you switch it off |
| Alarm | `binary_sensor` | On with any alarm. The list is in the `alarms` attribute |
| Air renewal, Ventilation, Dehumidification, Integration running | `binary_sensor` | What the air handling unit is doing |
| Pump | `binary_sensor` | Whether the pump is running |
| Supply temperature, Calculated supply temperature | `sensor` | The real one and the wanted one |
| Mixing valve | `sensor` | How far it is open |
| Communication | `binary_sensor` | Whether the control unit answers |
| Values out of sync | `binary_sensor` | On when the control unit does not keep a value. The list is in the `values` attribute |
| Realign now | `button` | Checks and sends everything without waiting for the hour |

Air entities are created only if there is an air handling unit.

### Each zone

| Entity | Type | Range |
|---|---|---|
| Heating | `climate` | 12-30 °C |
| Cooling | `climate` | 14-30 °C |
| Dehumidification | `humidifier` | 40-80% |
| Temperature, Humidity | `sensor` | |

Heating and cooling are two separate thermostats, both there all year. You can set the one of the other season in advance: it stays *idle* until its season comes.

## Examples

### A boost that ends on its own

In *Settings > Automations & scenes > Scripts*, create a script in *Restart* mode with three actions: turn on **Boost**, wait 1 hour, turn off **Boost**. In YAML:

```yaml
alias: Boost for 1 hour
mode: restart
sequence:
  - action: switch.turn_on
    target:
      entity_id: switch.rdz_boost
  - delay: "01:00:00"
  - action: switch.turn_off
    target:
      entity_id: switch.rdz_boost
```

### A notification for alarms

```yaml
alias: RDZ alarm
triggers:
  - trigger: state
    entity_id: binary_sensor.rdz_alarm
    to: "on"
actions:
  - action: notify.send_message
    target:
      entity_id: notify.your_phone
    data:
      message: "RDZ alarm: {{ state_attr('binary_sensor.rdz_alarm', 'alarms') }}"
```

Your entity IDs may differ: they depend on the language of Home Assistant.

## Troubleshooting

**Start from the diagnosis:** *Settings > Devices & services > RDZ*, the gear, then *Diagnosis*. It checks everything on the spot, and works even when the integration did not start.

| Problem | What to check |
|---|---|
| Could not connect | Address and port. Many converters accept a single connection: close other programs that use it |
| The converter answers, RDZ does not | Modbus ID, and the `ModBus Ext` protocol of supervisor S1 |
| A zone is missing | Only zones with a probe are proposed. Add the others from the page of the integration |
| Values out of sync | The value is outside the limits in the technical menu, or another program writes to the control unit |
| A change made on the panel disappears | It is meant to: see [Home Assistant is in charge](#read-this-first-home-assistant-is-in-charge) |

*Repairs* also warns you when the control unit has not answered for 15 minutes, does not keep a value, or has a schedule with too many blocks.

### Reporting a problem

Open an [issue](https://github.com/Jump-333/rdz-homeassistant/issues) and attach the file from *Download diagnostics*, on the page of the RDZ device. It leaves out the address of the converter and the names of the rooms. Have a look at it before posting, as issues are public.

## What is not included

Winter humidification, the temperature programs and the holidays of the control unit, heat pumps and boilers.

## Removing it

*Settings > Devices & services > RDZ > Delete*. The control unit goes on with the last values it received.

## Contributing

Reports from other systems are welcome, above all with cooling, more than one system or a USB adapter.

To try the integration without a real control unit, start the simulator and connect to `127.0.0.1`, port 8000:

```bash
python tests/simulator.py --port 8000
```

The tests run with `pytest` and need a `pytest-homeassistant-custom-component` made for Home Assistant 2026.12 or later. The registers are in [registers.py](custom_components/rdz/registers.py). To add a language, copy a file in [translations](custom_components/rdz/translations) and translate it.

## License

See [LICENSE](LICENSE). RDZ is a trademark of its owner, mentioned only to say what this integration works with.
