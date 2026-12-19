# ForgeLogic

An MCP server that controls Logic Pro by presenting itself as a virtual Mackie Control.
It does not use macOS Accessibility and does not poll the Logic window: Logic pushes its
state over MIDI, so it stays responsive.

## Requirements
- macOS, Python 3.10+
- Logic Pro (tested with 13.0.1 only)
- `numpy`, only for `analyze_audio`

## Install
1. Clone to a permanent location.
2. Register the server, for example with Claude Code:
   `claude mcp add --scope user forgelogic -- python3 /path/to/ForgeLogic/server.py`
3. Start a session and ask for the Logic status (this creates the MIDI ports "Claude Logic").
4. In Logic: Control Surfaces > Setup > New > Install > Mackie Control > Add,
   then set both Output Port and Input Port to "Claude Logic".

Only one running instance can control Logic at a time.

## Screenshots
Control Surfaces setup in Logic: Mackie Control with input and output port set to "Claude Logic".

![Control Surfaces setup](docs/setup.png)

The tracks that `logic_status` reports (channels 1-5 here) are the strips of the Logic mixer.

![Logic mixer](docs/mixer.png)

## Tools
`logic_status`, `logic_transport`, `logic_channel`, `logic_bank`, `logic_set_volume`,
`logic_inserts`, `logic_parameters`, `logic_set_parameter` (channel EQ and inserted plug-ins),
`logic_save`, `analyze_audio`, `backup_project`

Parameter names are the abbreviations Logic sends to the control surface (for example `Pea4Ga`,
`Thrs`, `Respns`). Inserting or removing plug-ins is not supported.

## Status
| Tested with real Logic | Tested only with the simulator |
|---|---|
| track status, mute, volume in dB, go to start, select, list inserts, read and set EQ / plug-in parameters, play, stop, record, save, bank scrolling, arm, solo | rewind, forward |

Run the simulator tests with `python3 test.py` (macOS only; does not need Logic).

## Limits
Import, bounce and region editing are not supported.

---
Not affiliated with or endorsed by Apple or Mackie. Logic Pro and Mackie Control are
trademarks of their respective owners.
