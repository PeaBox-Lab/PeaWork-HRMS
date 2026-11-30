# Windows desktop launcher

PeaWork can run as a local background service with **no visible command
window**. The launcher is a desktop shortcut that calls a VBScript wrapper,
which in turn starts a hidden PowerShell process manager.

## Files

| File | Purpose |
| --- | --- |
| `scripts/launch_peawork.vbs` | Hidden entry point used by the desktop shortcut. |
| `scripts/peawork_server.ps1` | Start/stop/status/restart process manager. |
| `scripts/create_desktop_shortcut.ps1` | Creates the desktop shortcuts. |
| `data/peawork-server.pid` | PID of the server started by the launcher. |
| `data/peawork-server.log` | Standard output (uvicorn access/startup). |
| `data/peawork-server.err.log` | Standard error. |

## Install

Run `install.bat` from the repository root. It will:

1. create `.venv` if needed;
2. install `requirements/v2.txt`;
3. run `python -m alembic upgrade head`;
4. create desktop shortcuts;
5. start the hidden server and open <http://127.0.0.1:8090>.

Desktop shortcuts:

- **PeaWork HRMS** — start the server in the background (no console).
- **PeaWork HRMS - Stop** — stop only the server started by the launcher.

To create shortcuts manually:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\create_desktop_shortcut.ps1
```

Add `-AllUsers` to place the shortcuts on the public desktop (requires
administrator rights).

## Manual control

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\peawork_server.ps1 -Action Start
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\peawork_server.ps1 -Action Status
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\peawork_server.ps1 -Action Restart
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\peawork_server.ps1 -Action Stop
```

Optional overrides:

```powershell
... -Action Start -BindHost 127.0.0.1 -Port 8090
```

## Foreground debugging

`start_peawork.bat` still starts uvicorn in the current console for debugging.
It no longer kills arbitrary processes listening on port 8090.

## Behaviour and safety

- The launcher hides both the VBScript-launched PowerShell window and the
  Python server console (`WindowStyle Hidden`).
- Start checks the recorded PID and the `/health/live` endpoint, so double
  clicks do not create duplicate servers.
- Stop uses only the PID in `data/peawork-server.pid`; it never kills an
  unrelated application that happens to use port 8090.
- If the PID file is stale or missing, Stop cleans it up safely.
- Both start and stop shortcuts work without administrator rights.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Browser shows "connection refused" | Check `data/peawork-server.err.log`; run the Status command; confirm port 8090 is free for PeaWork. |
| Shortcut does nothing | Ensure `.venv\Scripts\python.exe` exists (run `install.bat`), then recreate shortcuts. |
| Port already in use by another app | Stop the other app yourself or start PeaWork on another port with `-Port`; the launcher will not kill it. |
| Server starts but pages error | Check `data/peawork-server.log`; confirm `alembic upgrade head` was run. |
| Want to see startup errors live | Run `start_peawork.bat` in the foreground. |

## Browser URL

<http://127.0.0.1:8090>
