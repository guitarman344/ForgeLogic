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

## Tools
`logic_status`, `logic_transport`, `logic_channel`, `logic_bank`, `logic_set_volume`,
`logic_save`, `analyze_audio`, `backup_project`

## Status
| Tested with real Logic | Tested only with the simulator |
|---|---|
| track status, mute, volume in dB, go to start | play, record, save, bank scrolling, arm, solo, select |

Run the simulator tests with `python3 test.py` (macOS only; does not need Logic).

## Limits
Plug-ins, import and bounce are not supported.

---
Not affiliated with or endorsed by Apple or Mackie. Logic Pro and Mackie Control are
trademarks of their respective owners.
