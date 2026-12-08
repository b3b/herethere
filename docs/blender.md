# Connecting to Blender

Use the `there-cli` skill to work with an interactive Blender scene from a
coding agent. The agent can inspect objects, run Blender Python, and check the
results in the same scene while Blender stays open.

## Start a session with your coding agent

On a Linux desktop with Blender installed, set up your workspace and
[install the skill](coding_agents.md#install-the-skill) using a `herethere`
release that includes the Blender launcher. Open your coding agent in that
workspace and ask it to work with Blender. For example:

> Use the `there-cli` skill to start or reconnect to Blender and list the
> objects in the current scene.

The agent runs the launcher. It creates a local connection profile with
credentials and an SSH host key, then starts Blender or reconnects to the
session for that profile. On the first launch, Blender can install
`herethere` and its dependencies using its bundled Python if downloads are
allowed. The agent uses the same profile for later scene commands.

Save any edits you want to keep as a `.blend` file before closing the Blender
window.

## Launcher options

You can ask your agent to use these options or run the launcher yourself.
The default profile is `~/.config/herethere/blender.env`, or
`$XDG_CONFIG_HOME/herethere/blender.env` when `XDG_CONFIG_HOME` is set. A new
default profile uses loopback port `8022`.

| Option | When to use it |
| --- | --- |
| `ensure --blender /path/to/blender` | Choose a Blender executable. The launcher otherwise uses `blender` from `PATH`. |
| `--config PATH` | Select a different profile. Put it before both `ensure` and `there`. For a new session, choose a free port with `ensure --port PORT`. |
| `ensure --online` | Enable Blender's online mode for this launch so it can download missing dependencies. |
| `ensure --offline` | Require an existing installation or cache. |
| `ensure --timeout SECONDS` | Allow more time for startup or dependency installation. The default is 180 seconds. |
| `ensure --wheel /path/to/herethere.whl` | Select a specific build, such as an unpublished wheel built with `uv build --wheel`. Use the same wheel on later `ensure` calls for that build. A first launch can still need to download dependencies. |

To run the launcher yourself from the workspace:

```sh
launch=.agents/skills/there-cli/scripts/blender/launch.py
uv run python "$launch" ensure --online
uv run python "$launch" there --json get 'bpy.context.scene.name'
```

The launcher passes arguments after `there` to the CLI with the selected
profile. Use the default foreground mode for commands that touch
`bpy` so they run on Blender's main thread.

## Startup logs and locks

The launcher uses `launch.lock` to prevent concurrent calls from starting
duplicate Blender instances. It stores the lock and `blender.log` in the same
private runtime directory under `/tmp`.

```text
/tmp/herethere-blender-<uid>/<profile-path-sha256>/
```

`<uid>` is your Linux user ID. `<profile-path-sha256>` is the SHA-256 hash of
the resolved absolute path to the connection profile. If Blender exits during
startup, the launcher reports the full path to `blender.log`. Reconnecting to a
running session only reads the profile and connects over localhost.
