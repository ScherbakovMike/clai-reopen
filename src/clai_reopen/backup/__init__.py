"""Session backups: every session's files in a zip, in a folder the user picks (a Google Drive, iCloud Drive,
OneDrive or Dropbox folder carries them to the user's other PCs), and back.

    engine.run_backup()     back up what changed (the window, the watcher, `clai-reopen backup`)
    engine.list_backups()   what the folder holds, from this PC and others
    restore.plan/apply()    put sessions back, here or on another PC

See layout.py for the folder, archive.py for the files, sessions.py for what a session is per CLI, crypto.py
for the password protection.
"""
