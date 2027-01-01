# Backing up sessions

clai-reopen can copy your Claude Code, Codex and Antigravity sessions into a folder you choose, and put
them back later, on the same computer or another one. Point it at a folder that Google Drive, iCloud
Drive, OneDrive or Dropbox syncs, and the sync app carries the backups to your other computers. There
is no account to sign in to: clai-reopen only writes files to a folder.

Why bother:
- Claude Code deletes sessions after 30 days unless you change `cleanupPeriodDays`. A backup keeps them.
- A new laptop, a reinstalled OS or a wiped WSL distro no longer means losing the conversations.
- You can pick up on your desktop the session you started on your laptop.

## Setting it up

**In the window:** Settings → **Backup**.

1. **Choose…** a folder, or click one of the synced folders clai-reopen found (Google Drive, OneDrive,
   iCloud Drive, Dropbox).
2. Pick what to include: which CLIs, and on Windows the sessions inside WSL.
3. Click **Back up now**. The first backup tells you how many sessions and how much data it is about to
   copy, and asks before it starts.
4. If you want, turn on **Back up automatically** (every hour, 6 hours, day or week). It runs while
   clai-reopen keeps watching in the background (Settings → General), and only sessions that changed
   since the last backup are copied again.

To back up just some sessions, check them in **Before restart** or **All sessions** and click **Back up**
next to Reopen, or right-click one and pick **Back up this session**. That copies them now, from any CLI
or environment, even ones the settings leave out.

Each session in those two tabs has a cloud next to its status:

| Icon | Means |
|---|---|
| green cloud with a check | backed up, and not used since |
| amber cloud with an arrow | used since its last backup: the next backup copies it again |
| grey cloud, struck through | not backed up (point at it to see why, if the settings leave it out) |

Point at the cloud to see when the last backup was made. The icons come from the backup folder's
catalog, so they show backups made on other computers too. They catch up within 5 minutes of a
background backup. With a password that isn't remembered, they appear once you enter it in **Backups**.

**From a terminal:**

```sh
clai-reopen backup setup --folder "G:\My Drive" --auto --every 24
clai-reopen backup              # back up now (only what changed)
clai-reopen backup --dry-run    # how many sessions, how much data, without writing anything
clai-reopen backup status       # the settings and the last run
```

## Restoring

**In the window:** the **Backups** tab (Ctrl+3) lists every backed-up session, grouped by computer and
environment, with one of these labels:

| Label | Meaning |
|---|---|
| Only in backup | Not on this computer. Restoring adds it. |
| Also on this PC | The same session is here, with the same content. |
| Newer in backup | The backup has more of the conversation than this computer. |

Tick the sessions and click **Restore**, or double-click one. Right-click for **Restore as a copy**
(Claude Code and Codex: the session gets a new id and the original stays as it is). After restoring,
clai-reopen offers to open the restored sessions.

**From a terminal:**

```sh
clai-reopen backups                     # what's in the folder, from every computer
clai-reopen restore 65d31cc9            # restore by id (a prefix is enough)
clai-reopen restore 65d31cc9 --dry-run  # where it would go, and what state it's in
clai-reopen open 65d31cc9               # then reopen it as usual
```

`restore` options: `--machine NAME` (only that computer's backups), `--to-env TEXT` (into a WSL distro,
for example `--to-env wsl:Ubuntu`), `--map OLD=NEW` (see below), `--as-copy`, `--force`, `--no-wsl`.

### Different folders on the other computer

A session belongs to a project folder. When that folder doesn't exist on the computer you restore to,
clai-reopen first swaps the old home folder for the new one (`C:\Users\sam\code\api` becomes
`C:\Users\samuel\code\api`). For anything else, tell it:

```sh
clai-reopen restore 65d31cc9 --map "C:\Users\sam\code=/home/sam/src"
```

Restoring between Windows, macOS and Linux works the same way. One exception: clai-reopen on Windows
can't restore an Antigravity session into a WSL distro. Run `clai-reopen restore` inside the distro for
those.

### What restoring never does

- It doesn't touch a session that is running. Close it first.
- It doesn't overwrite a session that has **more** in it on this computer than in the backup, unless you
  agree (the window asks; on the command line, `--force`).
- Whatever it replaces is moved first to a `.clai-reopen-restore` folder inside the CLI's own folder
  (`~/.claude/.clai-reopen-restore/<time>/`, and the same under `~/.codex` and `~/.gemini/antigravity-cli`).
  Delete those folders when you no longer need them.
- Every archive is checked against its SHA-256 before anything is written.

## Password protection

Settings → Backup → **Protect backups with a password** (or `clai-reopen backup setup --encrypt`).

Sessions hold whatever the CLIs read: source code, the contents of `.env` files, tokens you pasted.
With a password, each archive and the list of sessions are encrypted with AES-256-GCM before they are
written to the folder, so the cloud service and anyone else with the folder see only file names and
sizes. The key is derived from the password with scrypt.

- **Remember it on this computer** keeps the key where only your account can read it: Windows DPAPI,
  the macOS Keychain, or the Linux Secret Service (a file readable only by you when there is none).
  Automatic backups need it.
- On another computer, the Backups tab asks for the password once (`clai-reopen backups` and `restore`
  ask too, or read `CLAI_REOPEN_BACKUP_PASSWORD`).
- **There is no way back from a lost password.** Write it down somewhere safe.
- Changing the password, or turning it off, asks for the current one (unless it is remembered). The
  next backup then rewrites every archive with the new password, or without one, including the sessions
  that are no longer on this computer, and removes the old files. Until that backup has run, the old
  password still opens what it protected.

The installers and standalone downloads include the encryption. With `pip` or `pipx`, install the
extra: `pipx install "clai-reopen[encryption]"` (or `pipx inject clai-reopen cryptography`). Without
it everything else works and the password switch is greyed out.

## What is in a backup

One zip per session, holding the session's files exactly as the CLI wrote them:

| CLI | Included | Never included |
|---|---|---|
| Claude Code | the transcript, its sub-agent and tool-result files, file history, `session-env`, `tasks`, and the session's lines of `history.jsonl` | `.credentials.json`, `~/.claude.json`, the per-project `memory` folder |
| Codex | the rollout file, and the session's lines of `session_index.jsonl` and `history.jsonl` | `auth.json`, the sandbox's secrets, caches, `threads` database (Codex rebuilds it) |
| Antigravity | the conversation database (copied with SQLite's backup API, so it is consistent while agy writes it), its sub-agent conversations, the `brain` folder, and its row of `conversation_summaries.db` | `antigravity-oauth-token`, `implicit/`, `presence/` |

Sign-in files are never copied, so restoring a session never signs you in anywhere: sign in to the
CLI on the new computer as usual.

Sessions that a script started (`claude -p`, `codex exec`) and sessions with no prompt in them are left
out unless you turn on **Sessions started by scripts and tools**.

The backup keeps the newest copy of each session and, by default, 3 older ones (**Keep N older
copies**).

## The folder

```
<your folder>/clai-reopen-backups/
  README.txt
  machines/<computer>-<id>/          one folder per computer; only that computer writes to it
    machine.json                     its name, system and user name, and the password's check value
                                     (never the password or the key)
    index.json                       the list of its sessions (index.json.enc with a password)
    sessions/<environment>/<cli>/<session id>/<time>.zip      (.zip.enc with a password)
```

Because each computer writes only to its own folder, two computers backing up into the same synced
folder don't fight over files. Sync conflict copies (`index (1).json`) and half-written `.partial`
files are ignored.

Online-only files are fine: listing backups reads only the small `index.json` files, and an archive is
downloaded by the sync app only when you restore it.

## Things to know

- **Space.** The first backup copies everything, compressed. Claude Code sessions with long tool
  output can be large; `clai-reopen backup --dry-run` tells you the size first. Free tiers are 15 GB
  (Google Drive) and 5 GB (iCloud).
- **Don't use a shared folder** (a team drive, a folder shared with other people) unless the backups
  have a password.
- **Inside WSL**, clai-reopen backs up only that distro. On Windows, clai-reopen backs up Windows and
  the WSL distros that are running; it never starts a stopped distro for a backup.
- Restoring puts a session back **in the same CLI**. Continuing a Claude Code session in Codex (and the
  other way round) is planned for a later version.
