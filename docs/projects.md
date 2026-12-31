# Which project a session belongs to

Reports show a name. They compare an identifier. The two are kept apart, because unrelated folders often share a name such as `backend`.

| Seen as | What it is |
|---|---|
| `backend` | the name of the project's folder, as it is spelled there |
| `backend~3f9a1c2b` | the same, with the start of the identifier. Shown only when several projects in the report have that name (capitals ignored) |
| `project_id` in `--json` | the identifier. `null` without a project, or while the home has no key |

`projects`, `sessions`, `today`, `report`, `optimise --project`, `anomalies --by-project`, `task`, `history`, `experiment report` and the check on whether a verified improvement still holds all use it.

## How it is found

1. The folder is the one the agent recorded: the repository root if Hermes stored one, else the working directory.
2. TokenScope looks for `.git` there and in the folders above. A worktree has a `.git` file that names its repository, so a repository, its worktrees and its subfolders are one project. Only `.git`, when it is a file, and `commondir` are read. Git is never run.
3. With no repository, the project is the recorded folder itself.

The identifier is a hash (HMAC-SHA256) of that folder's full path, made with a random key. Capitals count, except where the filesystem ignores them.

Also:

- A submodule is a project of its own. Two clones of one repository are two projects, and a repository that you move or rename becomes a new one.
- Work in your home folder is `no project (home folder)`. A repository in the home folder itself (dotfiles) is ignored, or every folder below it would be one project.
- A network path (`\\server\share`) is never opened. Its project is the recorded folder.

## When the source names the project

An [SDK event](sdk.md) can carry `project`. For a session whose folder is not recorded, that name is the project:

- The agent's ledger keeps the name as it was sent, so reports show it while the ledger holds the calls. The [daily history](history.md) keeps the identifier only.
- Of a name with slashes the last part is shown: `acme/shop` reads `shop`, and is another project than `other/shop`.
- It is never the project of a folder, also when both are called `shop`: they read `shop~3f9a1c2b` and `shop~90d1e2f3`.
- If a session's calls name several, the last one counts. A session without `project` stays `unmatched`, and a call without a session id is in no project.

## When the folder is gone

A removed worktree, or a transcript from another machine, leaves only a path. Then:

- a folder below a repository that is still there belongs to that repository;
- a path with `/.claude/worktrees/` or `/.worktrees/` in it belongs to the folder before that;
- any other worktree **cannot be told from a project of its own** and is listed as one. `projects` says how many sessions are known by path alone (`path_only_sessions`).

`history` stores the identifier when it reads a session, usually while the folder is there, and keeps it after the folder is removed.

## Naming one on the command line

`optimise --project NAME` takes a name or `name~identifier`, as `projects` prints it. A name in its exact spelling comes first, then the same name in any capitals. If it stands for several projects, nothing is analysed: the command lists them and exits 2 (`status: ambiguous` in JSON). In `anomalies.json`, a name applies to every project it stands for, and an entry with an identifier wins over it.

## The key

`<home>/tokenscope/project.key` holds 32 random bytes, one key for all profiles of a home. A path can often be guessed, so an unkeyed hash of it could be reversed. The file is readable by you alone where the system supports that; on Windows it inherits the permissions of its folder. Someone with the key and the history file can check a guess. `share` and `export` contain neither names nor identifiers of projects. MCP tools name a project only inside a finding that is about it.

Only commands that write to the home make the key: the Hermes plugin, `ingest`, `history update` and stopping an experiment that is linked to a finding. Reports only read. Without a key (a new or read-only home, `demo`) they still tell projects apart, but `project_id` is `null`, the letters after `~` are new in every report, and hidden names read `project 1`, `project 2`.

The same key makes the hash by which a ledger knows the folder of agent files it was filled from ([automatic update](commands.md#automatic-update)).

If you delete the key, a new one is made. Old and new identifiers are then never compared, and the automatic update may ask for one `tokenscope ingest <agent>`.

## Results from before this

Earlier versions stored an unkeyed hash of the lower-case folder name, in the history file and in kept experiment results. Those cannot say which project they mean. If they cover more than 15% of the calls in a comparison, the answer is `cannot tell` and says so. `history` first looks up sessions that Hermes or the agent still has on record, so most of it needs nothing from you. The rest passes as new days are added.
