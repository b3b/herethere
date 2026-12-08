# Coding agent skills

`herethere` bundles the
[`there-cli` skill](https://github.com/b3b/herethere/tree/master/herethere/.agents/skills/there-cli)
for coding agents working with a live Python process. The skill guides agents
through connecting to the process, inspecting state and logs, running code,
and transferring files with `there`.

## Set up a workspace

On the client machine, use a project with `uv` and `herethere` installed.
To create a workspace from scratch, run:

```console
uv init --bare my-herethere-project
cd my-herethere-project
uv add herethere
```

## Install the skill

From the workspace, use [Library Skills](https://library-skills.io/) to link
`there-cli` into `.agents/skills`:

```console
uvx library-skills --skill there-cli
```

Run the same command after upgrading `herethere` to refresh the managed link.

## Check the connection

Start the server in the target process as described in the [server guide](here.md).
Create a `there.env` file in the workspace with the host, port, and credentials
for the running server. See the [connection file example](there_cli.md#connecting-to-a-target).
Then check the connection:

```console
uv run there --json ping
```

When the response reports `ok: true` and `response: "pong"`, open your coding
agent in the workspace and ask it to use the `there-cli` skill. See the
[CLI guide](there_cli.md) for command syntax and examples.
