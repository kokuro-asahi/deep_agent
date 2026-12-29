# Shared Skills

[DeepAgent Skill 开发与接入规范](../docs/skill-development.md)

This directory is the single source of truth for reusable, knowledge-oriented
DeepAgents skills. Copy or mount this whole directory into another project that
uses the same agent architecture; do not scatter a skill's instructions among
role prompts, application code, and ad-hoc documents.

Each skill has its own subdirectory and a `SKILL.md` file. The YAML frontmatter
`name` must match the subdirectory name.

```text
skills/
  your-skill-name/
    SKILL.md
    scripts/
    references/
    assets/
```

## Use in another agent project

Place the directory below that project's `AGENT_FILESYSTEM_ROOT`, then add the
following to its `.env`:

```dotenv
AGENT_FILESYSTEM_ROOT=/absolute/path/to/that-project
AGENT_SKILLS_PATHS=skills
```

The registry discovers only `*/SKILL.md` directly below each configured skills
directory. Nested skill files are internal modules of their parent package and
are not separate options in the skill picker. A package can set
`metadata.display_name` in its frontmatter to show a readable label while keeping
`name` as its stable skill ID. Restart the backend after changing `.env` or skill files, and enable
the required skill ID when a new conversation is created.

Malformed or unreadable package metadata is logged and excluded from discovery;
other packages stay available. If several packages declare the same ID, all
conflicting packages are excluded. Selecting an excluded ID returns an unknown
skill error. Skill resources are read-only through agent file tools in both
sandbox and local modes.

## Configuration and executable integrations

Keep reusable instructions, reference material, and static assets inside the
skill folder. A `SKILL.md` must never contain a secret or an environment-specific
endpoint. If a skill depends on backend tools or scripts, document the required
environment variables in `references/environment.md` inside that skill.

The application reads `.env` itself; a skill does not read `.env` directly.

To provide callable tools, a skill may add this explicit entrypoint:

```text
skills/your-skill-name/scripts/tools.py
```

That file exports `create_tools(context)` (or `get_tools()` for adapters that
need no package context), returning a list of named Python callable tools.
`context.definition` is the discovered package identity, and
`context.render(directory, payload)` saves validated input and invokes that
package's renderer in the current authenticated sandbox. Do not copy a skill ID
into application code. The backend loads tools only after the skill is selected for a
conversation. Other files in `scripts/` may support the entrypoint, but are not
registered automatically. This makes the executable interface deliberate and
avoids running unrelated helper files as tools.

Keep typed input schemas and submission functions in the package's `scripts/`
directory, using relative imports such as `from .schema import Report`.
Each package's server modules load in their own namespace, so sibling packages
can use the same helper filenames without sharing modules. These adapters run
in the backend process; this is code and loading isolation, not an OS sandbox
for untrusted Python. Do not install untrusted server adapters.
Concurrent imports wait for module initialization through Python's import locks;
an import that fails is removed from the module cache and may be retried.

An optional `get_runtime_files(context)` hook returns a mapping from relative
paths to bytes for public sandbox configuration. The package owns the explicit
allowlist of settings; never serialize the full settings object or credentials.
Runtime files must stay inside the selected package, cannot overwrite static
resources, and count toward the same upload budget.

Keep local computation in standalone CLI scripts inside the sandbox. For model-authored
JSON inputs, register a typed submission tool that validates fields, serializes the data,
and invokes the CLI. PPT, compliance auditing and story scoring use
this pattern; the model does not hand-write their report JSON. Publish generated files
through `publish_sandbox_files` using the renderer's manifest. Check the returned
status and file names. Do not ask the model to write download URLs. The server
provides links and cards from the published artifacts. The current
`input-script-evaluation` package uses its Markdown-to-PDF CLI; the retired
six-seat implementation and its dedicated backend hooks have been removed.
A skill package is uploaded once per new sandbox instance; live instances reuse its
files. Standalone sandbox scripts must not import server `app` modules or require
server credentials. The server-side `scripts/tools.py` adapter may call application
services. Keep remote adapters such as `enterprise-policy` in the same opt-in registry.

Selected skill packages, including fonts and assets, share a configurable
`SANDBOX_SKILLS_MAX_BYTES` upload budget (64 MiB by default). Child agents can read
the parent's selected skills; researcher/reviewer tool permissions and task
workspace boundaries remain restricted independently of skill discovery.
Children receive the selected instructions and their own workspace file tools,
without automatically inheriting the parent's skill tools. A package may explicitly
export `get_subagent_tools(context, agent_name, workspace)` for child capabilities;
for example, enterprise policy opts in to read-only search. Report submission
packages provide no child tools. Application runtime code must not special-case
skill IDs or tool names to enforce this rule.

## Run admission and sandbox dependencies

Declare hard requirements in the YAML metadata as a comma-separated string,
for example `requires: sandbox_enabled, video_generation_enabled`. Supported
keys are sandbox_enabled, image_generation_enabled, video_generation_enabled,
ppt_generation_enabled and subagents_enabled. Omit requirements for optional
features with a fallback. Unknown keys invalidate the package. Keep secrets
and host-specific paths out of this metadata.

Run admission checks the requested selection before creating a thread and the
stored selection for subsequent runs. Disabled requirements and oversized
packages return HTTP 422. The upload plan includes public runtime files and
file sizes. Only a new sandbox reads the actual asset payloads. Live instances
keep their original files until recreated. Deploy package changes with a
backend restart and a new sandbox.

Install the shared Python dependencies in the sandbox image using
`python3 -m pip install -r sandbox/requirements.txt`, then run
`python3 -m pip check` and `python3 sandbox/check_dependencies.py` in the image.
Keep package-local requirements for standalone use compatible with this list.
LibreOffice supports legacy Word import and PPT previews. FFmpeg enables
video editing. The API preflight checks server capabilities and file budgets.
Remote image dependencies are checked at image build time.
