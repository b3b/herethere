# Blender

Use Herethere when you need to inspect or edit the same interactive scene across calls. For a one-off background render or script, Blender's own CLI can run it directly.

## Start or reconnect on Linux

Use the Blender launcher for interactive scene tasks. Set `LAUNCH` to the absolute path of `scripts/blender/launch.py` in the installed `there-cli` skill and use the Python interpreter that has the Herethere client installed.

Use the Blender profile the user requested, the profile already established for this session, or a project-documented profile, in that order. If none applies, omit `--config` to use the launcher default. A temporary profile from an earlier test applies only to that test.

Run `ensure` before the first scene operation. On a fresh setup where dependency downloads are allowed, use `ensure --online` to install the matching Herethere release and its dependencies using Blender's Python.

If the user explicitly wants to edit an already open scene, use `ensure --reuse-only` to avoid starting another instance.

```sh
python -B "$LAUNCH" ensure --online
python -B "$LAUNCH" there --json run /absolute/path/to/scene_edit.py
```

For a custom profile, pass `--config /absolute/path/to/blender.env` before both `ensure` and `there`. Keep custom profile directories private and Git-ignored because they contain credentials and the SSH key. Choose a free port with `ensure --port PORT` when creating a second profile.

When the user specifies a Blender executable, pass `--blender /path/to/blender` on `ensure`. The launcher checks its version before reusing a session. Skip process searches, guessed profiles and extra probes. Reuse the returned profile for subsequent scene commands.

Use `ensure --offline` to require an existing installation or cache. Use `--wheel /absolute/path/to/file.whl` only to select a specific Herethere build. The wheel contains Herethere itself; a cold install can still need downloads for its dependencies. With this option, reuse requires the same wheel.

If `ensure` fails, diagnose the selected profile using the reported error. If Blender exited, the error includes the path to its startup log. Stay on that profile while troubleshooting.

## Work with the scene

Pass ordinary CLI arguments after the launcher's `there` action, including `run /absolute/path/to/script.py`. Run code that touches `bpy` on Blender's main thread by omitting `--worker` and `--background`. Inspect the open file and relevant scene data before editing. If a command times out, check the scene before retrying because the edit may already have taken effect.
